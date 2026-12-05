"""HTTP API for the frontend (frontend/lib/api.ts). Everything but /health needs the bearer token."""

from collections.abc import Iterator
from functools import cache

from fastapi import (
    APIRouter, Depends, FastAPI, Form, HTTPException, Request, Response, UploadFile,
)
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

MAX_UPLOAD_BYTES = 50 * 1024 * 1024

app = FastAPI(title="Uptake", docs_url=None, redoc_url=None, openapi_url=None)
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
def _memory_repo() -> InMemoryRepo:
    """Without a database, one repo for the process, so sessions outlive a request."""
    return InMemoryRepo()


# Not cached: a cached generator is used up by the first request, and every later one fails.
def get_repo() -> Iterator[Repo]:
    settings = Settings()
    if not settings.supabase_db_url:
        yield _memory_repo()
        return
    repo = SupabaseRepo(settings)
    try:
        yield repo
    finally:
        repo.close()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


router = APIRouter(prefix="/sessions", dependencies=[Depends(require_user)])


@router.post("")
def upload(
    source: str = Form(),
    pasted_text: str | None = Form(None),
    pasted_date: str | None = Form(None),
    file: UploadFile | None = None,
    repo: Repo = Depends(get_repo),
) -> SessionStatus:
    # shortcut: the cap applies after Starlette has spooled the request to disk; limit the body
    # size at the proxy before exposing this.
    data = file.file.read(MAX_UPLOAD_BYTES + 1) if file else None
    if data and len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "upload too large")
    if pasted_text is not None:  # browsers send form text with CRLF
        pasted_text = pasted_text.replace("\r\n", "\n")
    try:
        req = UploadRequest(source=source, pasted_text=pasted_text, pasted_date=pasted_date)
        return orchestrator.create(repo, req, data)
    except (pipeline.InvalidInput, ValidationError) as e:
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
    """Poll for the open batch, chat history and background progress."""
    return orchestrator.batch(repo, sid)


@router.post("/{sid}/answers")
def answers(sid: str, req: PostAnswersRequest, repo: Repo = Depends(get_repo)) -> SessionStatus:
    """Save any subset of the open batch and return while background work continues."""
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
    # Before selection nothing is shown: which chats the patient shares is not settled.
    shared = s.state != "INGESTED"
    return ProviderSessionView(
        session_id=sid, state=s.state, summary=orchestrator.summary(repo, sid),
        facts=orchestrator.facts(repo, sid), timeline=orchestrator.timeline(repo, sid),
        messages=orchestrator.messages(repo, s) if shared else [],
        questions=orchestrator.questions(repo, sid), answers=orchestrator.answers(repo, sid),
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
