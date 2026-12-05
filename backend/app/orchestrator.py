"""The deterministic intake state machine (SPEC §2): owns the loop, the budgets and termination.

INGESTED → SCREENED → EXTRACTED → CHECKED → (QUESTIONING ⇄ ANSWERED)* → COMPLETE → RENDERED,
or ESCALATED. The state is saved after every step, so a repeated request resumes a failed one.
"""

import re
import threading
import uuid
from collections import defaultdict
from pydantic import BaseModel

from app import llm
from app.db import Repo
from app.ingest import pipeline, portal
from app.models import (
    Answer, AnswerSubmission, ClinicalFact, CompletenessIn, Contradiction, ConversationInfo,
    EscalationState, FollowUpQuestion, Gap, QuestionBatch, QuestionGenIn, RedFlagResult,
    SessionState as State, SessionStatus, SourceMessage, SummarizerIn, Summary, TimelineRow,
    PatientQuestion, UploadRequest,
)

MAX_BATCH, MAX_ROUNDS, MAX_QUESTIONS = 5, 4, 20
CHIEF_COMPLAINT = "chief_complaint.primary_dermatology_concern"
# Failed mid-pipeline: the same request again picks up from here.
RESUMABLE = (State.SCREENED, State.ANSWERED, State.EXTRACTED, State.CHECKED, State.COMPLETE)


class NotFound(Exception):
    pass


class Conflict(Exception):
    """The request does not fit the session's state."""


class Session(BaseModel):
    id: str
    session_id: str
    state: State = State.INGESTED
    chats: list[ConversationInfo]
    red_flags: list[RedFlagResult] = []
    contradictions: list[Contradiction] = []
    gaps: list[Gap] = []
    round: int = 0
    batch: list[str] = []  # ids of the open questions
    unextracted: list[str] = []  # ids of answer messages awaiting extraction


class Row(BaseModel):
    """A shared type stored under a session-scoped row id: message and fact ids repeat across uploads."""
    id: str
    session_id: str
    version: int = 0
    item: dict


# shortcut: per-process locks; use a database lock before running more than one worker.
_locks: defaultdict[str, threading.Lock] = defaultdict(threading.Lock)


# --- Storage ---

def _add(repo: Repo, table: str, sid: str, key: str, item: BaseModel, version: int = 0) -> None:
    row_id = f"{sid}:{key}:{version}"
    repo.add(table, Row(id=row_id, session_id=sid, version=version, item=item.model_dump(mode="json")))


def _load(repo: Repo, table: str, sid: str, type):
    return [type.model_validate(r.item) for r in repo.query(table, Row, session_id=sid)]


def load(repo: Repo, sid: str) -> Session:
    session = repo.get("sessions", sid, Session)
    if session is None:
        raise NotFound("unknown session")
    return session


def _save(repo: Repo, s: Session) -> None:
    repo.update("sessions", s.id, **s.model_dump(mode="json", exclude={"id"}))


def _fact_versions(repo: Repo, sid: str) -> dict[str, Row]:
    latest: dict[str, Row] = {}
    for row in repo.query("facts", Row, session_id=sid):
        fid = row.item["id"]
        if fid not in latest or row.version > latest[fid].version:
            latest[fid] = row
    return latest


def facts(repo: Repo, sid: str) -> list[ClinicalFact]:
    return [ClinicalFact.model_validate(r.item) for r in _fact_versions(repo, sid).values()]


def _save_facts(repo: Repo, sid: str, new: list[ClinicalFact]) -> None:
    """Append-only: a changed fact is a new row version."""
    old = _fact_versions(repo, sid)
    for fact in new:
        prior = old.get(fact.id)
        if prior is None or ClinicalFact.model_validate(prior.item) != fact:
            _add(repo, "facts", sid, fact.id, fact, prior.version + 1 if prior else 0)


def messages(repo: Repo, s: Session) -> list[SourceMessage]:
    """Selected conversations and portal answers only: deselected chats are never processed or shown."""
    selected = {c.chat_id for c in s.chats if c.selected}
    return [
        m for m in _load(repo, "source_messages", s.id, SourceMessage)
        if m.source == "portal" or m.chat_id in selected
    ]


def questions(repo: Repo, sid: str) -> list[FollowUpQuestion]:
    return _load(repo, "questions", sid, FollowUpQuestion)


def answers(repo: Repo, sid: str) -> list[Answer]:
    return _load(repo, "answers", sid, Answer)


def summary(repo: Repo, sid: str) -> Summary | None:
    rows = _load(repo, "outputs", sid, Summary)
    return rows[-1] if rows else None


def timeline(repo: Repo, sid: str) -> list[TimelineRow]:
    return pipeline.module("timeline").build_timeline(facts(repo, sid))


# --- Views ---

def escalation(s: Session) -> EscalationState:
    escalated = s.state == State.ESCALATED
    message = None
    if escalated:
        text = (llm.ROOT / "schemas" / "escalation_message.md").read_text(encoding="utf-8")
        message = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL).strip()
    return EscalationState(escalated=escalated, message=message, red_flags=s.red_flags)


def status(s: Session) -> SessionStatus:
    return SessionStatus(session_id=s.id, state=s.state, escalation=escalation(s))


def batch(repo: Repo, sid: str) -> QuestionBatch:
    """The stored open batch. Reading never generates questions."""
    s = load(repo, sid)
    asked = {q.id: q for q in questions(repo, sid)}
    return QuestionBatch(
        session_id=sid, state=s.state, round=s.round, escalation=escalation(s),
        questions=[
            PatientQuestion(**asked[i].model_dump(include=set(PatientQuestion.model_fields)))
            for i in s.batch
        ],
    )


# --- Transitions ---

def create(repo: Repo, req: UploadRequest, data: bytes | None) -> SessionStatus:
    parsed = pipeline.parse(req.source, data, req.pasted_text, req.pasted_date)
    sid = uuid.uuid4().hex
    s = Session(id=sid, session_id=sid, chats=pipeline.classify(parsed))
    # shortcut: one insert per message; batch them in Repo if real exports make upload slow.
    for m in parsed:
        _add(repo, "source_messages", sid, f"{m.chat_id}:{m.id}", m)
    repo.add("sessions", s)
    return status(s)


def select(repo: Repo, sid: str, chat_ids: list[str]) -> SessionStatus:
    with _locks[sid]:
        s = load(repo, sid)
        chosen = set(chat_ids)
        if s.state == State.INGESTED:
            if unknown := chosen - {c.chat_id for c in s.chats}:
                raise pipeline.InvalidInput(f"unknown chat ids: {sorted(unknown)}")
            for c in s.chats:
                c.selected = c.chat_id in chosen
            # Red-flag screening disabled (user decision, 2026-12-05): no flags, no escalation.
            # s.red_flags = pipeline.screen(messages(repo, s))
            _screened(repo, s, State.SCREENED)
        elif s.state != State.ESCALATED:
            if s.state not in RESUMABLE or chosen != {c.chat_id for c in s.chats if c.selected}:
                raise Conflict("conversations are already selected")
        _advance(repo, s)
        return status(s)


def answer(repo: Repo, sid: str, submitted: list[AnswerSubmission]) -> SessionStatus:
    with _locks[sid]:
        s = load(repo, sid)
        if s.state == State.QUESTIONING:
            _record(repo, s, submitted)
        elif s.state not in (*RESUMABLE, State.ESCALATED) or not s.round:
            raise Conflict("no open questions")
        elif {a.question_id for a in submitted} - {a.question_id for a in answers(repo, sid)}:
            raise Conflict("no open questions")
        _advance(repo, s)
        return status(s)


def _screened(repo: Repo, s: Session, otherwise: State) -> None:
    emergency = any(f.flag_class == "emergency" for f in s.red_flags)
    s.state = State.ESCALATED if emergency else otherwise
    if emergency:
        s.batch = []
    _save(repo, s)


def _record(repo: Repo, s: Session, submitted: list[AnswerSubmission]) -> None:
    ids = [a.question_id for a in submitted]
    if sorted(ids) != sorted(s.batch):
        raise pipeline.InvalidInput("answer each open question exactly once")
    asked = {q.id: q for q in questions(repo, s.id)}
    submitted = [portal.normalize(a) for a in submitted]
    try:
        new = [(a, portal.answer_message(s.id, asked[a.question_id], a)) for a in submitted]
    except ValueError as e:
        raise pipeline.InvalidInput(str(e)) from e
    # Red-flag screening disabled (user decision, 2026-12-05): no flags, no escalation.
    # flags = pipeline.screen([m for _, m in new])
    flags = []
    for a, m in new:
        _add(repo, "source_messages", s.id, m.id, m)
        record = Answer(
            **a.model_dump(), field_ids=asked[a.question_id].target_field_ids, message_id=m.id
        )
        _add(repo, "answers", s.id, a.question_id, record)
    s.red_flags += flags
    s.batch = []
    # An opt-out states nothing, so there is nothing to extract from it.
    s.unextracted = [m.id for a, m in new if not a.terminal]
    _screened(repo, s, State.ANSWERED)


def _advance(repo: Repo, s: Session) -> None:
    """Run until the patient has questions to answer or the intake has ended."""
    steps = {
        State.SCREENED: _extract,
        State.ANSWERED: _extract,
        State.EXTRACTED: _check,
        State.CHECKED: _ask,
        State.COMPLETE: _render,
    }
    while step := steps.get(s.state):
        step(repo, s)
        _save(repo, s)


def _extract(repo: Repo, s: Session) -> None:
    new = messages(repo, s)
    if s.state == State.ANSWERED:
        new = [m for m in new if m.id in s.unextracted]
    if new:
        found, s.contradictions = pipeline.extract(new, facts(repo, s.id))
        _save_facts(repo, s.id, found)
    s.unextracted = []
    s.state = State.EXTRACTED


def _check(repo: Repo, s: Session) -> None:
    s.gaps = pipeline.module("agents.completeness").run_completeness(CompletenessIn(
        facts=facts(repo, s.id), answers=answers(repo, s.id), contradictions=s.contradictions,
    )).gaps
    s.state = State.CHECKED


def _words(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.lower()))


def _ask(repo: Repo, s: Session) -> None:
    asked, given = questions(repo, s.id), answers(repo, s.id)
    room = min(MAX_BATCH, MAX_QUESTIONS - len(asked))
    closed = {f for a in given if a.terminal for f in a.field_ids}
    gaps = [g for g in s.gaps if g.field_id not in closed]
    if not gaps or s.round >= MAX_ROUNDS or room <= 0:
        s.state = State.COMPLETE
        return

    current = facts(repo, s.id)
    complaint = "; ".join(
        f.name for f in current
        if CHIEF_COMPLAINT in f.field_ids and f.subject == "self" and not f.negated
        and f.asserted_by != "ai_suggestion" and f.superseded_by is None
    )
    out = pipeline.module("agents.question_gen").run_question_gen(QuestionGenIn(
        gaps=gaps, facts=current, chief_complaint=complaint, messages=messages(repo, s),
        asked=asked, answers=given,
    ))

    seen = {_words(q.text) for q in asked}
    targeted: set[str] = set()
    fresh = []
    # Highest priority first, so it wins when two questions overlap.
    for q in sorted(out.questions, key=lambda q: q.priority):
        fields = set(q.target_field_ids)
        not_open = q.kind == "form_filling" and not fields <= {g.field_id for g in gaps}
        if not_open or _words(q.text) in seen or fields & (closed | targeted):
            continue
        seen.add(_words(q.text))
        targeted |= fields
        fresh.append(q)
    order_batch = pipeline.module("validators").order_batch  # sensitive topics last
    # Own ids: the generator's may repeat across rounds.
    picked = [q.model_copy(update={"id": uuid.uuid4().hex}) for q in order_batch(fresh[:room])]
    if not picked:
        s.state = State.COMPLETE
        return
    for q in picked:
        _add(repo, "questions", s.id, q.id, q)
    s.round += 1
    s.batch = [q.id for q in picked]
    s.state = State.QUESTIONING


def _render(repo: Repo, s: Session) -> None:
    summarizer = pipeline.module("agents.summarizer")
    out = summarizer.run_summarizer(SummarizerIn(facts=facts(repo, s.id)))
    result = summarizer.build_summary(
        out, messages(repo, s), s.gaps, s.contradictions, s.red_flags
    )
    _add(repo, "outputs", s.id, "summary", result, version=len(_load(repo, "outputs", s.id, Summary)))
    s.state = State.RENDERED
