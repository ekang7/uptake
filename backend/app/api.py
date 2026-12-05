from datetime import date as CalendarDate
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from secrets import token_urlsafe
from typing import Annotated, Literal
from uuid import uuid4

import psycopg
from fastapi import Cookie, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import Field, TypeAdapter
from starlette.concurrency import run_in_threadpool

from .agents.completeness import CompletenessInput, run_completeness
from .agents.question_gen import ResearchReplay
from .agents.safety import escalation_messages
from .agents.summarizer import SummarizationInput, run_summarization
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


def require_summary(saved: dict) -> None:
    if isinstance(provider_result(saved), Escalated):
        raise HTTPException(409, "No summary is available for approval.")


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


def session_owner(uptake_owner: Annotated[str | None, Cookie()] = None) -> str:
    if not uptake_owner:
        raise HTTPException(404, "Intake session unavailable.")
    return owner_key(uptake_owner)


def create_app(
    *,
    settings: Settings | None = None,
    test_repository: MemoryDatabase | None = None,
    replay: Path | None = None,
    screened_at: datetime | None = None,
    research_replay: ResearchReplay | None = None,
    budget: Budget | None = None,
    record: Path | None = None,
) -> FastAPI:
    if record is not None and test_repository is None:
        raise ValueError("Recording requires a synthetic in-memory intake")
    app = FastAPI(title="Uptake")
    agent_options = dict(settings=settings, replay=replay, budget=budget, record=record)
    orchestrator = Orchestrator(screened_at=screened_at, research_replay=research_replay, **agent_options)

    def repository() -> Database | MemoryDatabase:
        if test_repository is not None:
            return test_repository
        config = settings if settings is not None else Settings()
        if config.supabase_db_url is None:
            raise HTTPException(503, "Intake is temporarily unavailable.")
        return Database(config)

    @app.exception_handler(CompletionError)
    @app.exception_handler(psycopg.Error)
    async def service_error(request: Request, error: Exception) -> JSONResponse:
        return JSONResponse({"detail": "Intake is temporarily unavailable."}, status_code=503, headers=PRIVATE)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post(INTAKE_PATH, status_code=201, response_model=Review)
    async def intake(request: Request, response: Response) -> Review:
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
        token = token_urlsafe(32)
        await run_in_threadpool(repo.create_session, owner_key(token), session_id,
                                review=ReviewData.dump_python(chats, mode="json"))
        response.set_cookie("uptake_owner", token, path=f"{INTAKE_PATH}/{session_id}",
                            httponly=True, samesite="strict", secure=request.url.scheme == "https")
        response.headers.update(PRIVATE)
        return Review(session_id=session_id, conversations=[
            ConversationReview(chat_id=chat.identity.chat_id, chat_title=chat.title, relevant=chat.relevant)
            for chat in chats
        ])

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
        saved = await run_in_threadpool(select_intake, repository(), owner, session_id, selection, interactive=False)
        return provider_result(saved)

    @app.post(f"{INTAKE_PATH}/{{session_id}}/state", response_model=PatientState)
    async def start_intake(
        session_id: str, request: Request, response: Response, owner: Annotated[str, Depends(session_owner)],
    ) -> PatientState:
        selection = await read_intake_json(request, Selection)
        response.headers.update(PRIVATE)
        saved = await run_in_threadpool(select_intake, repository(), owner, session_id, selection, interactive=True)
        return patient_state(InteractiveIntake.model_validate(saved))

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

    def load_intake(owner: str, session_id: str) -> dict:
        saved = repository().intake_data(owner, session_id, "intake")
        if saved is None:
            raise HTTPException(404, "Intake session unavailable.")
        return saved

    @app.get(f"{INTAKE_PATH}/{{session_id}}/state", response_model=PatientState)
    def get_state(session_id: str, response: Response, owner: Annotated[str, Depends(session_owner)]) -> PatientState:
        saved = load_intake(owner, session_id)
        if "state" not in saved:
            raise HTTPException(404, "Interactive intake unavailable.")
        response.headers.update(PRIVATE)
        return patient_state(InteractiveIntake.model_validate(saved))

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

        saved = await run_in_threadpool(repository().update_intake, owner, session_id, transition)
        if saved is None:
            raise HTTPException(404, "Intake session unavailable.")
        response.headers.update(PRIVATE)
        return patient_state(InteractiveIntake.model_validate(saved))

    @app.get(f"{INTAKE_PATH}/{{session_id}}/outputs", response_model=IntakeOutput | Escalated)
    def get_outputs(
        session_id: str, response: Response, owner: Annotated[str, Depends(session_owner)],
    ) -> IntakeOutput | Escalated:
        response.headers.update(PRIVATE)
        return provider_result(load_intake(owner, session_id))

    @app.get(f"{INTAKE_PATH}/{{session_id}}/approval", response_model=Approval)
    def get_approval(
        session_id: str, response: Response, owner: Annotated[str, Depends(session_owner)],
    ) -> Approval:
        saved = load_intake(owner, session_id)
        require_summary(saved)
        response.headers.update(PRIVATE)
        return Approval(approved_at=saved.get("approved_at"))

    @app.post(f"{INTAKE_PATH}/{{session_id}}/approval", response_model=Approval)
    def approve(
        session_id: str, response: Response, owner: Annotated[str, Depends(session_owner)],
    ) -> Approval:
        def transition(saved: dict | None) -> tuple[SessionState, dict] | None:
            if saved is None:
                raise HTTPException(409, "No summary is available for approval.")
            require_summary(saved)
            if saved.get("approved_at"):
                return None
            return SessionState.RENDERED, {**saved, "approved_at": datetime.now(UTC).isoformat()}

        saved = repository().update_intake(owner, session_id, transition)
        if saved is None:
            raise HTTPException(404, "Intake session unavailable.")
        response.headers.update(PRIVATE)
        return Approval(approved_at=saved["approved_at"])

    @app.get(f"{INTAKE_PATH}/{{session_id}}/exports/{{format}}")
    def export(
        session_id: str, format: Literal["pdf", "json"], owner: Annotated[str, Depends(session_owner)],
    ) -> Response:
        saved = repository().intake_data(owner, session_id, "intake")
        if saved is None:
            raise HTTPException(404, "Intake export unavailable.")
        result = provider_result(saved)
        if isinstance(result, Escalated):
            raise HTTPException(404, "Intake export unavailable.")
        data = render_pdf(result) if format == "pdf" else render_json(result)
        return Response(data, media_type=f"application/{format}", headers={
            **PRIVATE, "Content-Disposition": f'attachment; filename="uptake-summary.{format}"',
        })

    return app


app = create_app()
