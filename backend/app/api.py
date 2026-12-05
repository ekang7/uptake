"""HTTP API for the frontend (frontend/lib/api.ts). Everything but /health needs the bearer token."""

from email import policy
from email.parser import BytesParser
from functools import cache

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from app import orchestrator
from app.auth import audit, require_user
from app.config import Settings
from app.db import InMemoryRepo, Repo, SupabaseRepo
from app.ingest import pipeline
from app.models import (
    ConversationList, PostAnswersRequest, ProviderSessionView, QuestionBatch, SessionStatus,
    SetSelectionRequest, SummaryResponse, TimelineResponse, UploadRequest,
)

app = FastAPI(title="Uptake")
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"http://(localhost|127\.0\.0\.1)(:\d+)?",
    allow_methods=["GET", "POST"],
    allow_headers=["Authorization", "Content-Type"],
)


@app.exception_handler(orchestrator.NotFound)
def _not_found(request: Request, e: Exception):
    return JSONResponse({"detail": str(e)}, 404)


@app.exception_handler(orchestrator.Conflict)
def _conflict(request: Request, e: Exception):
    return JSONResponse({"detail": str(e)}, 409)


@cache
def get_repo() -> Repo:
    settings = Settings()
    return SupabaseRepo(settings) if settings.supabase_db_url else InMemoryRepo()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


router = APIRouter(prefix="/sessions", dependencies=[Depends(require_user)])


async def _multipart(request: Request) -> dict[str, bytes]:
    """Form parts by name. stdlib parser: python-multipart is not a dependency."""
    content_type = request.headers.get("content-type", "")
    if not content_type.startswith("multipart/form-data"):
        raise HTTPException(422, "expected multipart/form-data")
    # shortcut: the whole upload is held in memory with no size cap; add one before exposing this.
    head = b"Content-Type: " + content_type.encode("latin-1") + b"\r\n\r\n"
    form = BytesParser(policy=policy.HTTP).parsebytes(head + await request.body())
    return {
        part.get_param("name", header="content-disposition"): part.get_payload(decode=True)
        for part in form.iter_parts()
    }


@router.post("")
def upload(parts: dict = Depends(_multipart), repo: Repo = Depends(get_repo)) -> SessionStatus:
    data = parts.pop("file", None)
    try:
        fields = {k: v.decode() for k, v in parts.items()}
        if "pasted_text" in fields:  # browsers send form text with CRLF
            fields["pasted_text"] = fields["pasted_text"].replace("\r\n", "\n")
        req = UploadRequest.model_validate(fields)
        return orchestrator.create(repo, req, data)
    except (pipeline.InvalidInput, UnicodeDecodeError, ValidationError) as e:
        if isinstance(e, ValidationError) and e.title != UploadRequest.__name__:
            raise  # an agent's output failed validation: a server fault
        # Not str(e): validation errors echo the uploaded text.
        raise HTTPException(422, "could not read the upload") from e


@router.get("/{sid}/conversations")
def conversations(sid: str, repo: Repo = Depends(get_repo)) -> ConversationList:
    return ConversationList(session_id=sid, conversations=orchestrator.load(repo, sid).chats)


@router.post("/{sid}/selection")
def selection(sid: str, req: SetSelectionRequest, repo: Repo = Depends(get_repo)) -> SessionStatus:
    try:
        return orchestrator.select(repo, sid, req.chat_ids)
    except pipeline.InvalidInput as e:
        raise HTTPException(422, str(e)) from e


@router.get("/{sid}/questions")
def questions(sid: str, repo: Repo = Depends(get_repo)) -> QuestionBatch:
    return orchestrator.batch(repo, sid)


@router.post("/{sid}/answers")
def answers(sid: str, req: PostAnswersRequest, repo: Repo = Depends(get_repo)) -> SessionStatus:
    try:
        return orchestrator.answer(repo, sid, req.answers)
    except pipeline.InvalidInput as e:
        raise HTTPException(422, str(e)) from e


def _rendered(repo: Repo, sid: str):
    orchestrator.load(repo, sid)
    summary = orchestrator.summary(repo, sid)
    if summary is None:
        raise orchestrator.Conflict("no summary yet")
    return summary


@router.get("/{sid}/summary")
def summary(
    sid: str, repo: Repo = Depends(get_repo), user: str = Depends(require_user)
) -> SummaryResponse:
    result = _rendered(repo, sid)
    audit(repo, user, "read_summary", sid)
    return SummaryResponse(session_id=sid, summary=result, facts=orchestrator.facts(repo, sid))


@router.get("/{sid}/timeline")
def timeline(
    sid: str, repo: Repo = Depends(get_repo), user: str = Depends(require_user)
) -> TimelineResponse:
    orchestrator.load(repo, sid)
    audit(repo, user, "read_timeline", sid)
    return TimelineResponse(session_id=sid, rows=orchestrator.timeline(repo, sid))


@router.get("/{sid}/provider")
def provider(
    sid: str, repo: Repo = Depends(get_repo), user: str = Depends(require_user)
) -> ProviderSessionView:
    s = orchestrator.load(repo, sid)
    audit(repo, user, "read_provider_view", sid)
    # Before selection is screened nothing is shown: which chats the patient shares is not settled.
    shared = s.state != "INGESTED"
    return ProviderSessionView(
        session_id=sid, state=s.state, summary=orchestrator.summary(repo, sid),
        facts=orchestrator.facts(repo, sid), timeline=orchestrator.timeline(repo, sid),
        messages=orchestrator.messages(repo, s) if shared else [],
        questions=orchestrator.questions(repo, sid), answers=orchestrator.answers(repo, sid),
        escalation=orchestrator.escalation(s),
    )


@router.get("/{sid}/export/{kind}")
def export(
    sid: str, kind: str, repo: Repo = Depends(get_repo), user: str = Depends(require_user)
) -> Response:
    if kind not in ("pdf", "json"):
        raise HTTPException(404, "export is pdf or json")
    result = _rendered(repo, sid)
    audit(repo, user, f"export_{kind}", sid)
    exporter = pipeline.module("export")
    args = orchestrator.facts(repo, sid), orchestrator.timeline(repo, sid)
    if kind == "pdf":
        body, media = exporter.export_pdf(result, *args), "application/pdf"
    else:
        body, media = exporter.export_json(sid, result, *args), "application/json"
    headers = {"Content-Disposition": f'attachment; filename="summary.{kind}"'}
    return Response(body, media_type=media, headers=headers)


app.include_router(router)
