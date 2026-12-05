from datetime import date as CalendarDate
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import Field, TypeAdapter
from starlette.concurrency import run_in_threadpool

from .agents.completeness import CompletenessInput, run_completeness
from .agents.question_gen import ResearchReplay
from .agents.safety import escalation_messages
from .agents.summarizer import SummarizationInput, run_summarization
from .auth import AUTH_COOKIE, Identity, auth_request, unauthorized, verify_identity
from .config import Settings
from .db import Database, MemoryDatabase
from .ingest.chatgpt import parse_chatgpt
from .ingest.claude import parse_claude
from .ingest.paste import parse_pasted
from .llm import Budget, CompletionError
from .models import AnswerStatus, AnswerType, ChatId, Contract, NonBlank, SafetyFlag, SessionState
from .orchestrator import ANSWER_OPTIONS, AnswerBatch, InteractiveIntake, InvalidAnswer, Orchestrator, StaleBatch
from .outputs import IntakeOutput, PatientView
from .outputs.render import render_json, render_pdf
from .pipeline import ReviewedConversation, process_selection, review_conversations

INTAKE_PATH = "/api/intake"
MAX_UPLOAD = 8 * 1024 * 1024  # Also fits through Next's default proxy body limit.
MAX_PASTE = 256 * 1024  # Encoded JSON request body.
MAX_PARSED_TEXT = 256 * 1024  # Extracted transcript text sent for relevance review, including uploads.
MAX_CONVERSATIONS = 100
MAX_MESSAGES = 1000
PRIVATE = {"Cache-Control": "no-store"}
ReviewData = TypeAdapter(list[ReviewedConversation])


class Paste(Contract):
    text: NonBlank
    date: CalendarDate | None = None


class SignIn(Contract):
    email: NonBlank
    password: NonBlank


class ConversationReview(Contract):
    chat_id: ChatId
    chat_title: str
    relevant: bool


class Review(Contract):
    session_id: str
    conversations: list[ConversationReview]


class Selection(Contract):
    chat_ids: list[ChatId] = Field(min_length=1, max_length=MAX_CONVERSATIONS)


class Escalated(Contract):
    status: Literal["escalated"] = "escalated"
    escalation: list[str]
    red_flags: list[SafetyFlag]


class FinishedIntake(Contract):
    approved_at: datetime | None = None
    approved_by: str | None = None
    approved_digest: str | None = None
    selection: list[ChatId]
    result: IntakeOutput | Escalated


class PatientQuestion(Contract):
    id: str
    text: str
    answer_type: AnswerType
    choices: list[str] | None


class PatientState(Contract):
    state: SessionState
    round: int
    questions: list[PatientQuestion]
    answer_options: dict[AnswerStatus, str]
    escalation: list[str]
    result: PatientView | None


def patient_state(intake: InteractiveIntake) -> PatientState:
    active = intake.state == SessionState.QUESTIONING
    return PatientState(
        state=intake.state, round=len(intake.batches),
        questions=[
            PatientQuestion(id=q.id, text=q.text, answer_type=q.answer_type, choices=q.choices)
            for q in (intake.batches[-1] if active else [])
        ],
        answer_options=ANSWER_OPTIONS if active else {},
        escalation=escalation_messages(intake.safety),
        result=intake.result.patient_view if intake.result else None,
    )


class Approval(Contract):
    approved_at: datetime | None


def summary_digest(saved: dict) -> str:
    result = provider_result(saved)
    if isinstance(result, Escalated):
        raise HTTPException(409, "No summary is available for approval.")
    return sha256(render_json(result)).hexdigest()


def approval_matches(saved: dict, digest: str) -> bool:
    return bool(saved.get("approved_at") and saved.get("approved_by") and saved.get("approved_digest") == digest)


def provider_result(saved: dict) -> IntakeOutput | Escalated:
    if "state" not in saved:
        return FinishedIntake.model_validate(saved).result
    intake = InteractiveIntake.model_validate(saved)
    if intake.state == SessionState.ESCALATED:
        return Escalated(escalation=escalation_messages(intake.safety), red_flags=intake.safety.flags)
    if intake.result is None:
        raise HTTPException(409, "Intake is still in progress.")
    return intake.result


async def read_body(request: Request, limit: int) -> bytes:
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > limit:
            raise HTTPException(413, "Input exceeds the size limit.")
        data.extend(chunk)
    return bytes(data)


def owner_key(token: str) -> str:
    return sha256(token.encode()).hexdigest()


def require_browser_header(request: Request) -> None:
    # Cross-origin forms cannot set this header and the API does not allow CORS.
    if request.headers.get("X-Uptake-Request") != "1":
        raise HTTPException(403, "Browser request header required.")


def create_app(
    *,
    settings: Settings | None = None,
    test_repository: MemoryDatabase | None = None,
    test_identities: dict[str, Identity] | None = None,
    replay: Path | None = None,
    screened_at: datetime | None = None,
    research_replay: ResearchReplay | None = None,
    budget: Budget | None = None,
    record: Path | None = None,
) -> FastAPI:
    if record is not None and test_repository is None:
        raise ValueError("Recording requires a synthetic in-memory intake")
    if test_identities is not None and not isinstance(test_repository, MemoryDatabase):
        raise ValueError("Synthetic identities require an in-memory repository")
    identities = dict(test_identities) if test_identities is not None else None
    app = FastAPI(title="Uptake")
    agent_options = dict(settings=settings, replay=replay, budget=budget, record=record)
    orchestrator = Orchestrator(screened_at=screened_at, research_replay=research_replay, **agent_options)

    def config() -> Settings:
        return settings if settings is not None else Settings()

    def repository() -> Database | MemoryDatabase:
        if test_repository is not None:
            return test_repository
        options = config()
        if options.supabase_db_url is None:
            raise HTTPException(503, "Intake is temporarily unavailable.")
        return Database(options)

    def authenticate(request: Request) -> Identity:
        if (authorization := request.headers.get("Authorization")) is not None:
            scheme, _, token = authorization.partition(" ")
            if scheme.lower() != "bearer":
                raise unauthorized()
        else:
            token = request.cookies.get(AUTH_COOKIE, "")
        if not token or not token.isascii() or len(token) > 8192 or not token.isprintable() or " " in token:
            raise unauthorized()
        if identities is not None:
            if token not in identities:
                raise unauthorized()
            identity = identities[token]
        else:
            identity = verify_identity(config(), token)
        if authorization is None and request.method == "POST":
            require_browser_header(request)
        return identity

    def session_owner(identity: Annotated[Identity, Depends(authenticate)]) -> str:
        return identity.id

    def provider_identity(identity: Annotated[Identity, Depends(authenticate)]) -> Identity:
        if not identity.provider:
            raise HTTPException(403, "Provider access required.", headers=PRIVATE)
        return identity

    @app.exception_handler(CompletionError)
    @app.exception_handler(psycopg.Error)
    async def service_error(request: Request, error: Exception) -> JSONResponse:
        return JSONResponse({"detail": "Intake is temporarily unavailable."}, status_code=503, headers=PRIVATE)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/api/auth/sign-in", status_code=204)
    async def sign_in(request: Request) -> Response:
        require_browser_header(request)
        if identities is not None:
            raise HTTPException(503, "Sign-in is unavailable in the offline app.")
        credentials = await read_intake_json(request, SignIn)
        data = await run_in_threadpool(
            auth_request, config(), "POST", "token?grant_type=password", json=credentials.model_dump(),
        )
        token = data.get("access_token")
        expires = data.get("expires_in")
        if not isinstance(token, str) or not token or type(expires) is not int or expires <= 0:
            raise HTTPException(503, "Sign-in is temporarily unavailable.")
        response = Response(status_code=204, headers=PRIVATE)
        response.set_cookie(AUTH_COOKIE, token, max_age=expires, path="/api", httponly=True,
                            samesite="strict", secure=True)
        return response

    @app.get("/api/auth/me")
    def me(response: Response, identity: Annotated[Identity, Depends(authenticate)]) -> dict[str, bool]:
        response.headers.update(PRIVATE)
        return {"provider": identity.provider}

    @app.post("/api/auth/sign-out", status_code=204)
    def sign_out(request: Request) -> Response:
        require_browser_header(request)
        response = Response(status_code=204, headers=PRIVATE)
        response.delete_cookie(AUTH_COOKIE, path="/api", httponly=True,
                               samesite="strict", secure=True)
        return response

    @app.post(INTAKE_PATH, status_code=201, response_model=Review)
    async def intake(request: Request, response: Response, owner: Annotated[str, Depends(session_owner)]) -> Review:
        repo = repository()
        content_type = request.headers.get("content-type", "").split(";", 1)[0]
        try:
            if content_type == "application/json":
                pasted = Paste.model_validate_json(await read_body(request, MAX_PASTE))
                messages = parse_pasted(pasted.text, pasted.date)
            elif content_type == "application/octet-stream":
                data = await read_body(request, MAX_UPLOAD)
                parser = parse_chatgpt if data.startswith(b"PK") else parse_claude
                messages = await run_in_threadpool(parser, data)
            else:
                raise HTTPException(415, "Unsupported input format.")
        except ValueError:
            raise HTTPException(400, "Invalid conversation input.") from None

        if not messages:
            raise HTTPException(400, "No conversations were found.")
        if (len(messages) > MAX_MESSAGES or len({message.chat_id for message in messages}) > MAX_CONVERSATIONS
                or sum(len(message.text.encode("utf-8", errors="replace")) for message in messages) > MAX_PARSED_TEXT):
            raise HTTPException(413, "Input exceeds the size limit.")

        chats = await run_in_threadpool(review_conversations, messages, **agent_options)
        session_id = uuid4().hex
        await run_in_threadpool(repo.create_session, owner, session_id,
                                review=ReviewData.dump_python(chats, mode="json"))
        response.headers.update(PRIVATE)
        return Review(session_id=session_id, conversations=[
            ConversationReview(chat_id=chat.identity.chat_id, chat_title=chat.title, relevant=chat.relevant)
            for chat in chats
        ])

    @app.post(f"{INTAKE_PATH}/{{session_id}}/claim", status_code=204)
    def claim(session_id: str, request: Request, owner: Annotated[str, Depends(session_owner)]) -> Response:
        if token := request.cookies.get("uptake_owner"):
            repository().claim_session(owner, session_id, owner_key(token))
        return Response(status_code=204, headers=PRIVATE)

    async def read_intake_json[T: Contract](request: Request, model: type[T]) -> T:
        if request.headers.get("content-type", "").split(";", 1)[0] != "application/json":
            raise HTTPException(415, "Unsupported input format.")
        try:
            return model.model_validate_json(await read_body(request, 32 * 1024))
        except ValueError:
            raise HTTPException(400, "Invalid intake input.") from None

    @app.post(f"{INTAKE_PATH}/{{session_id}}/outputs", response_model=IntakeOutput | Escalated)
    async def outputs(
        session_id: str, request: Request, response: Response, owner: Annotated[str, Depends(session_owner)],
    ) -> IntakeOutput | Escalated:
        selection = await read_intake_json(request, Selection)
        response.headers.update(PRIVATE)
        repo = repository()
        saved = await run_in_threadpool(select_intake, repo, owner, session_id, selection, interactive=False)
        result = provider_result(saved)
        await run_in_threadpool(repo.audit_access, session_id, owner, "read_output")
        return result

    @app.post(f"{INTAKE_PATH}/{{session_id}}/state", response_model=PatientState)
    async def start_intake(
        session_id: str, request: Request, response: Response, owner: Annotated[str, Depends(session_owner)],
    ) -> PatientState:
        selection = await read_intake_json(request, Selection)
        response.headers.update(PRIVATE)
        repo = repository()
        saved = await run_in_threadpool(select_intake, repo, owner, session_id, selection, interactive=True)
        return await run_in_threadpool(audited_patient_state, repo, owner, session_id, saved)

    def select_intake(
        repo: Database | MemoryDatabase, owner: str, session_id: str, selection: Selection, *, interactive: bool,
    ) -> dict:
        raw_review = repo.intake_data(owner, session_id, "review")
        if raw_review is None:
            raise HTTPException(404, "Intake session unavailable.")
        chats = ReviewData.validate_python(raw_review)
        relevant = {chat.identity.chat_id: chat.identity for chat in chats if chat.relevant}
        chat_ids = sorted(set(selection.chat_ids))
        if not set(chat_ids) <= relevant.keys() or len(chat_ids) != len(selection.chat_ids):
            raise HTTPException(400, "Invalid conversation selection.")

        def transition(saved: dict | None) -> tuple[SessionState, dict] | None:
            if saved is not None:
                if saved["selection"] != chat_ids or ("state" in saved) != interactive:
                    raise HTTPException(409, "This intake already has a selection.")
                return None
            processed = process_selection(chats, [relevant[ident] for ident in chat_ids],
                                          screened_at=screened_at, **agent_options)
            if interactive:
                intake = orchestrator.start(chat_ids, processed)
                return intake.state, intake.model_dump(mode="json")
            if processed.state == SessionState.ESCALATED:
                result = Escalated(escalation=processed.escalation, red_flags=processed.safety.flags)
                state = SessionState.ESCALATED
            else:
                reconciled = processed.reconciliation
                assert reconciled is not None
                gaps = run_completeness(CompletenessInput(
                    facts=reconciled.facts, contradictions=reconciled.contradictions, transcript=processed.messages,
                ), synthetic=record is not None, **agent_options)
                result = run_summarization(SummarizationInput(
                    facts=reconciled.facts, messages=processed.messages, contradictions=reconciled.contradictions,
                    open_gaps=gaps, red_flags=processed.safety.flags,
                ), synthetic=record is not None, **agent_options)
                state = SessionState.RENDERED
            return state, FinishedIntake(selection=chat_ids, result=result).model_dump(mode="json")

        saved = repo.update_intake(owner, session_id, transition)
        if saved is None:
            raise HTTPException(404, "Intake session unavailable.")
        return saved

    def load_intake(repo: Database | MemoryDatabase, actor_id: str, session_id: str, *, provider: bool = False) -> dict:
        saved = repo.intake_data(actor_id, session_id, "intake", provider=provider)
        if saved is None:
            raise HTTPException(404, "Intake session unavailable.")
        return saved

    def audited_patient_state(repo: Database | MemoryDatabase, owner: str, session_id: str, saved: dict) -> PatientState:
        result = patient_state(InteractiveIntake.model_validate(saved))
        if result.result is not None or result.state == SessionState.ESCALATED:
            repo.audit_access(session_id, owner, "read_patient_summary")
        return result

    @app.get(f"{INTAKE_PATH}/{{session_id}}/state", response_model=PatientState)
    def get_state(session_id: str, response: Response, owner: Annotated[str, Depends(session_owner)]) -> PatientState:
        repo = repository()
        saved = load_intake(repo, owner, session_id)
        if "state" not in saved:
            raise HTTPException(404, "Interactive intake unavailable.")
        response.headers.update(PRIVATE)
        return audited_patient_state(repo, owner, session_id, saved)

    @app.post(f"{INTAKE_PATH}/{{session_id}}/answers", response_model=PatientState)
    async def submit_answers(
        session_id: str, request: Request, response: Response, owner: Annotated[str, Depends(session_owner)],
    ) -> PatientState:
        batch = await read_intake_json(request, AnswerBatch)

        def transition(saved: dict | None) -> tuple[SessionState, dict]:
            if saved is None or "state" not in saved:
                raise HTTPException(404, "Interactive intake unavailable.")
            intake = InteractiveIntake.model_validate(saved)
            try:
                intake = orchestrator.submit(intake, batch)
            except StaleBatch as error:
                raise HTTPException(409, str(error)) from None
            except InvalidAnswer:
                raise HTTPException(400, "Invalid answers for the active batch.") from None
            return intake.state, intake.model_dump(mode="json")

        repo = repository()
        saved = await run_in_threadpool(repo.update_intake, owner, session_id, transition)
        if saved is None:
            raise HTTPException(404, "Intake session unavailable.")
        response.headers.update(PRIVATE)
        return await run_in_threadpool(audited_patient_state, repo, owner, session_id, saved)

    @app.get(f"{INTAKE_PATH}/{{session_id}}/outputs", response_model=IntakeOutput | Escalated)
    def get_outputs(
        session_id: str, response: Response, actor: Annotated[Identity, Depends(authenticate)],
    ) -> IntakeOutput | Escalated:
        repo = repository()
        result = provider_result(load_intake(repo, actor.id, session_id, provider=actor.provider))
        repo.audit_access(session_id, actor.id, "read_output")
        response.headers.update(PRIVATE)
        return result

    @app.get(f"{INTAKE_PATH}/{{session_id}}/approval", response_model=Approval)
    def get_approval(
        session_id: str, response: Response, actor: Annotated[Identity, Depends(authenticate)],
    ) -> Approval:
        repo = repository()
        saved = load_intake(repo, actor.id, session_id, provider=actor.provider)
        approved = approval_matches(saved, summary_digest(saved))
        repo.audit_access(session_id, actor.id, "read_approval")
        response.headers.update(PRIVATE)
        return Approval(approved_at=saved["approved_at"] if approved else None)

    @app.post(f"{INTAKE_PATH}/{{session_id}}/approval", response_model=Approval)
    def approve(
        session_id: str, response: Response, actor: Annotated[Identity, Depends(provider_identity)],
    ) -> Approval:
        def transition(saved: dict | None) -> tuple[SessionState, dict] | None:
            if saved is None:
                raise HTTPException(409, "No summary is available for approval.")
            digest = summary_digest(saved)
            if approval_matches(saved, digest):
                return None
            return SessionState.RENDERED, {
                **saved, "approved_at": datetime.now(UTC).isoformat(), "approved_by": actor.id,
                "approved_digest": digest,
            }

        saved = repository().update_intake(actor.id, session_id, transition, provider_only=True)
        if saved is None:
            raise HTTPException(404, "Intake session unavailable.")
        response.headers.update(PRIVATE)
        return Approval(approved_at=saved["approved_at"])

    @app.get(f"{INTAKE_PATH}/{{session_id}}/exports/{{format}}")
    def export(
        session_id: str, format: Literal["pdf", "json"], actor: Annotated[Identity, Depends(authenticate)],
    ) -> Response:
        repo = repository()
        saved = load_intake(repo, actor.id, session_id, provider=actor.provider)
        result = provider_result(saved)
        if isinstance(result, Escalated):
            raise HTTPException(404, "Intake export unavailable.")
        data = render_pdf(result) if format == "pdf" else render_json(result)
        repo.audit_access(session_id, actor.id, f"export_{format}")
        return Response(data, media_type=f"application/{format}", headers={
            **PRIVATE, "Content-Disposition": f'attachment; filename="uptake-summary.{format}"',
        })

    return app


app = create_app()
