"""The deterministic intake state machine (SPEC §2): owns the loop, the budgets and termination.

INGESTED → SELECTED → EXTRACTED → CHECKED → QUESTIONING → COMPLETE → RENDERED.
The state is saved after every step, so a repeated request resumes a failed one.
"""

import logging
import re
import threading
import uuid
from collections import defaultdict
from collections.abc import Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor

from pydantic import BaseModel

from app.db import Repo
from app.ingest import pipeline, portal
from app.models import (
    Answer, AnswerSubmission, ClinicalFact, CompletenessIn, Contradiction, ConversationInfo,
    FollowUpQuestion, Gap, QuestionBatch, QuestionGenIn, QuestionTurn,
    SessionState as State, SessionStatus, SourceMessage, SummarizerIn, Summary, TimelineRow,
    PatientQuestion, UploadRequest,
)

MAX_BATCH, MAX_FORM_QUESTIONS, MAX_EXTRA_QUESTIONS = 3, 20, 6
CHIEF_COMPLAINT = "chief_complaint.primary_dermatology_concern"
# Failed mid-pipeline: the same request again picks up from here.
INITIAL = (State.SELECTED, State.ANSWERED, State.EXTRACTED, State.CHECKED)
RESUMABLE = (*INITIAL, State.QUESTIONING, State.COMPLETE)
log = logging.getLogger(__name__)


class NotFound(Exception):
    pass


class Conflict(Exception):
    """The request does not fit the session's state."""


class Session(BaseModel):
    id: str
    session_id: str
    state: State = State.INGESTED
    chats: list[ConversationInfo]
    contradictions: list[Contradiction] = []
    gaps: list[Gap] = []
    round: int = 0
    batch: list[str] = []  # ids of the open questions
    unextracted: list[str] = []  # ids of answer messages awaiting extraction
    asked: list[str] | None = None  # older sessions served every question row they saved
    pending: list[str] | None = None  # None means still to prepare; [] means exhausted
    pending_baseline: dict[str, int] = {}  # targeted fact versions at generation time


class Row(BaseModel):
    """A shared type stored under a session-scoped row id: message and fact ids repeat across uploads."""
    id: str
    session_id: str
    version: int = 0
    item: dict


# shortcut: per-process locks and worker queue; use a durable queue and database locks for multiple workers.
_locks: defaultdict[str, threading.Lock] = defaultdict(threading.Lock)
_running: set[str] = set()
_submit = ThreadPoolExecutor(max_workers=4).submit


# --- Storage ---

def _add(repo: Repo, table: str, sid: str, key: str, item: BaseModel, version: int = 0) -> None:
    row_id = f"{sid}:{key}:{version}"
    repo.add(table, Row(id=row_id, session_id=sid, version=version, item=item.model_dump(mode="json")))


def _put(repo: Repo, table: str, sid: str, key: str, item: BaseModel) -> None:
    """Add, or overwrite the row a failed earlier attempt left."""
    row_id = f"{sid}:{key}:0"
    if repo.get(table, row_id, Row) is None:
        _add(repo, table, sid, key, item)
    else:
        repo.update(table, row_id, item=item.model_dump(mode="json"))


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
    s = load(repo, sid)
    return _asked(s, _load(repo, "questions", sid, FollowUpQuestion))


def _asked(s: Session, rows: list[FollowUpQuestion]) -> list[FollowUpQuestion]:
    if s.asked is None:
        return rows
    by_id = {q.id: q for q in rows}
    return [by_id[i] for i in s.asked]


def answers(repo: Repo, sid: str) -> list[Answer]:
    return _load(repo, "answers", sid, Answer)


def summary(repo: Repo, sid: str) -> Summary | None:
    rows = _load(repo, "outputs", sid, Summary)
    return rows[-1] if rows else None


def timeline(repo: Repo, sid: str) -> list[TimelineRow]:
    return pipeline.module("timeline").build_timeline(facts(repo, sid))


# --- Views ---

def status(s: Session) -> SessionStatus:
    return SessionStatus(session_id=s.id, state=s.state)


def batch(repo: Repo, sid: str) -> QuestionBatch:
    """Return the open questions and recover any interrupted background work."""
    _kick(repo, sid)
    with _locks[sid]:
        s = load(repo, sid)
        rows = _load(repo, "questions", sid, FollowUpQuestion) if s.round else []
        visible = {q.id: q for q in rows}
        given = {a.question_id: a for a in answers(repo, sid)} if s.round else {}
        return QuestionBatch(
            session_id=sid, state=s.state, round=s.round,
            working=_next_step(s) is not None, remaining_in_batch=len(s.batch),
            questions=[PatientQuestion(**visible[i].model_dump(include=set(PatientQuestion.model_fields)))
                       for i in s.batch],
            history=[QuestionTurn(question=q.text, answer=given[q.id]) for q in _asked(s, rows)
                     if q.id in given and q.id not in s.batch],
        )


# --- Transitions ---

def create(repo: Repo, req: UploadRequest, data: bytes | None) -> SessionStatus:
    parsed = pipeline.parse(req.source, data, req.pasted_text, req.pasted_date)
    sid = uuid.uuid4().hex
    s = Session(id=sid, session_id=sid, chats=pipeline.classify(parsed), asked=[])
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
            s.state = State.SELECTED
            _save(repo, s)
        elif s.state not in RESUMABLE or chosen != {c.chat_id for c in s.chats if c.selected}:
            raise Conflict("conversations are already selected")
        initialize = s.state in INITIAL and sid not in _running
        if initialize:
            _running.add(sid)
    if initialize:
        _drive(repo, sid, initial_only=True)
    _kick(repo, sid)
    return status(load(repo, sid))


def answer(repo: Repo, sid: str, submitted: list[AnswerSubmission]) -> SessionStatus:
    with _locks[sid]:
        s = load(repo, sid)
        if not s.round or s.state not in (*RESUMABLE, State.RENDERED):
            raise Conflict("no open questions")
        _record(repo, s, submitted)
    _kick(repo, sid)
    return status(s)


def _record(repo: Repo, s: Session, submitted: list[AnswerSubmission]) -> None:
    ids = [a.question_id for a in submitted]
    if not ids or len(set(ids)) != len(ids):
        raise pipeline.InvalidInput("submit one or more distinct questions")
    prior = {a.question_id for a in answers(repo, s.id)}
    if set(ids) - set(s.batch) - prior:
        if not s.batch:
            raise Conflict("no open questions")
        raise pipeline.InvalidInput("question is not open")
    submitted = [portal.normalize(a) for a in submitted if a.question_id in s.batch]
    if not submitted:
        return  # a retry after the answer was committed
    rows = _load(repo, "questions", s.id, FollowUpQuestion)
    asked = {q.id: q for q in rows}
    try:
        new = [(a, portal.answer_message(s.id, asked[a.question_id], a)) for a in submitted]
    except ValueError as e:
        raise pipeline.InvalidInput(str(e)) from e
    for a, m in new:
        # Keyed by question and overwritten, so a retry after a partly saved batch replaces it.
        _put(repo, "source_messages", s.id, f"answer:{a.question_id}", m)
        record = Answer(
            **a.model_dump(), field_ids=asked[a.question_id].target_field_ids, message_id=m.id
        )
        _put(repo, "answers", s.id, a.question_id, record)
    s.batch = [qid for qid in s.batch if qid not in ids]
    # An opt-out states nothing, so there is nothing to extract from it.
    s.unextracted.extend(m.id for a, m in new if not a.terminal)
    _promote(repo, s, rows)
    _save(repo, s)


def _next_step(s: Session):
    if s.state in (State.SELECTED, State.ANSWERED):
        return _extract
    if s.state == State.EXTRACTED:
        return _check
    prepare = s.state == State.QUESTIONING and s.pending is None
    if s.state == State.CHECKED or (prepare and s.batch):
        return _prepare_next
    if s.unextracted:
        return _extract
    if prepare:
        return _prepare_next
    if s.state == State.COMPLETE:
        return _render
    return None


def _kick(repo: Repo, sid: str) -> None:
    with _locks[sid]:
        if sid in _running or _next_step(load(repo, sid)) is None:
            return
        _running.add(sid)
    try:
        _submit(_background, repo, sid)
    except BaseException:
        with _locks[sid]:
            _running.discard(sid)
        raise


def _background(repo: Repo, sid: str) -> None:
    try:
        with repo.worker() as worker:
            _drive(worker, sid)
    except Exception as e:
        # Exceptions from agents can contain patient text. State still describes the unfinished work.
        log.error("intake background step failed (%s)", type(e).__name__)


def _drive(repo: Repo, sid: str, *, initial_only: bool = False) -> None:
    """Drain a session's work in order. Requests can save answers between snapshots and commits."""
    try:
        while True:
            with _locks[sid]:
                s = load(repo, sid)
                step = _next_step(s) if not initial_only or s.state in INITIAL else None
                if step is None:
                    _running.remove(sid)
                    return
            step(repo, sid)
    except BaseException:
        with _locks[sid]:
            _running.remove(sid)
        raise


def _extract(repo: Repo, sid: str) -> None:
    with _locks[sid]:
        s = load(repo, sid)
        claimed = set(s.unextracted)
        new = messages(repo, s)
        if s.state != State.SELECTED:
            new = [m for m in new if m.id in claimed]
        current = facts(repo, sid) if new else []
    if new:
        found, contradictions = pipeline.extract(new, current)
    with _locks[sid]:
        s = load(repo, sid)
        if new:
            _save_facts(repo, sid, found)
            s.contradictions = contradictions
        s.unextracted = [i for i in s.unextracted if i not in claimed]
        if s.state in (State.SELECTED, State.ANSWERED):
            s.state = State.EXTRACTED
        _save(repo, s)


def _completeness(
    current: list[ClinicalFact], given: list[Answer], contradictions: list[Contradiction]
) -> list[Gap]:
    return pipeline.module("agents.completeness").run_completeness(CompletenessIn(
        facts=current, answers=given, contradictions=contradictions,
    )).gaps


def _check(repo: Repo, sid: str) -> None:
    with _locks[sid]:
        s = load(repo, sid)
        current, given = facts(repo, sid), answers(repo, sid)
    gaps = _completeness(current, given, s.contradictions)
    with _locks[sid]:
        s.gaps = gaps
        s.state = State.CHECKED
        _save(repo, s)


def _words(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.lower()))


def _fresh(
    candidates: Iterable[FollowUpQuestion], asked: list[FollowUpQuestion],
    closed: set[str], open_fields: set[str],
) -> Iterator[FollowUpQuestion]:
    seen = {_words(q.text) for q in asked}
    targeted = {f for q in asked for f in q.target_field_ids}
    for q in candidates:
        fields = set(q.target_field_ids)
        words = _words(q.text)
        if (q.kind == "form_filling" and (not fields or not fields <= open_fields)
                or words in seen or fields & (closed | targeted)):
            continue
        yield q
        seen.add(words)
        targeted.update(fields)


def _ask(
    gaps: list[Gap], current: list[ClinicalFact], given: list[Answer],
    asked: list[FollowUpQuestion], source: list[SourceMessage],
) -> list[FollowUpQuestion]:
    form_room = MAX_FORM_QUESTIONS - sum(q.kind == "form_filling" for q in asked)
    extra_room = MAX_EXTRA_QUESTIONS - sum(q.kind != "form_filling" for q in asked)
    closed = {f for a in given if a.terminal for f in a.field_ids}
    targeted = {f for q in asked for f in q.target_field_ids}
    gaps = [g for g in gaps if g.field_id not in closed | targeted]
    form_slots = max(0, min(MAX_BATCH, form_room, len(gaps)))
    extra_slots = max(0, min(MAX_BATCH - form_slots, extra_room))
    if not (form_slots or extra_slots):
        return []

    complaint = "; ".join(
        f.name for f in current
        if CHIEF_COMPLAINT in f.field_ids and f.subject == "self" and not f.negated
        and f.asserted_by != "ai_suggestion" and f.superseded_by is None
    )
    run_question_gen = pipeline.module("agents.question_gen").run_question_gen
    input = QuestionGenIn(
        gaps=gaps if form_slots else [], facts=current, chief_complaint=complaint,
        messages=source, asked=asked, answers=given, form_slots=form_slots, extra_slots=extra_slots,
    )
    open_fields = {g.field_id for g in input.gaps}
    candidates = run_question_gen(input).questions
    picked = _pick(candidates, asked, closed, open_fields, form_slots, extra_slots)
    if not picked and form_slots and not extra_slots and extra_room > 0:
        # Form candidates can all fail grounding. Extras still have a chance to be asked.
        extra_slots = min(MAX_BATCH, extra_room)
        extra_input = input.model_copy(update={"gaps": [], "form_slots": 0, "extra_slots": extra_slots})
        picked = _pick(run_question_gen(extra_input).questions, asked, closed, set(), 0, extra_slots)
    order_batch = pipeline.module("validators").order_batch  # sensitive topics last within each kind
    return sorted(order_batch(picked), key=lambda q: q.kind != "form_filling")


def _pick(
    candidates: list[FollowUpQuestion], asked: list[FollowUpQuestion], closed: set[str],
    open_fields: set[str], form_slots: int, extra_slots: int,
) -> list[FollowUpQuestion]:
    candidates = sorted(candidates, key=lambda q: (q.kind != "form_filling", q.priority))
    slots = {True: form_slots, False: extra_slots}
    picked = []
    eligible = (q for q in candidates if slots[q.kind == "form_filling"])
    for q in _fresh(eligible, asked, closed, open_fields):
        picked.append(q)
        slots[q.kind == "form_filling"] -= 1
    return picked


def _prepare_next(repo: Repo, sid: str) -> None:
    with _locks[sid]:
        s = load(repo, sid)
        asked = _asked(s, _load(repo, "questions", sid, FollowUpQuestion))
        versions = _fact_versions(repo, sid)
        current = [ClinicalFact.model_validate(row.item) for row in versions.values()]
        # An earlier request can have written an answer row before failing to commit the session.
        given = [a for a in answers(repo, sid) if a.question_id not in s.batch]
        committed = {a.message_id for a in given}
        source = [m for m in messages(repo, s) if m.source != "portal" or m.id in committed]
    gaps = s.gaps if s.state == State.CHECKED else _completeness(current, given, s.contradictions)
    picked = _ask(gaps, current, given, asked, source)
    fields = {f for q in picked for f in q.target_field_ids}
    with _locks[sid]:
        s = load(repo, sid)
        s.gaps = gaps
        s.asked = [q.id for q in asked]
        s.pending_baseline = {f.id: versions[f.id].version for f in current if fields.intersection(f.field_ids)}
        s.pending = []
        for q in picked:
            # Generator ids can repeat across rounds; uncommitted rows never become visible.
            q = q.model_copy(update={"id": uuid.uuid4().hex})
            _add(repo, "questions", sid, q.id, q)
            s.pending.append(q.id)
        if s.state == State.CHECKED:
            s.state = State.QUESTIONING
        if not s.batch:
            _promote(repo, s, _load(repo, "questions", sid, FollowUpQuestion))
        _save(repo, s)


def _promote(repo: Repo, s: Session, rows: list[FollowUpQuestion]) -> None:
    if s.batch or s.pending is None:
        return
    if not s.pending:
        s.state = State.COMPLETE
        return

    by_id = {q.id: q for q in rows}
    pending = [by_id[i] for i in s.pending]
    targets = {f for q in pending for f in q.target_field_ids}
    closed = {f for a in answers(repo, s.id) for f in a.field_ids}
    if targets:
        conflicting = {f for c in s.contradictions for f in c.field_ids}
        for fid, row in _fact_versions(repo, s.id).items():
            if s.pending_baseline.get(fid) != row.version:
                fact = ClinicalFact.model_validate(row.item)
                if fact.superseded_by is None:
                    closed.update(set(fact.field_ids) - conflicting)
    s.batch = [q.id for q in _fresh(pending, _asked(s, rows), closed, {g.field_id for g in s.gaps})]
    s.pending = None
    s.pending_baseline = {}
    if s.batch:
        s.round += 1
        s.asked.extend(s.batch)


def _render(repo: Repo, sid: str) -> None:
    with _locks[sid]:
        s = load(repo, sid)
        if result := summary(repo, sid):
            s.gaps = result.open_gaps
            s.state = State.RENDERED
            _save(repo, s)
            return
        current, source, given = facts(repo, sid), messages(repo, s), answers(repo, sid)
    gaps = _completeness(current, given, s.contradictions) if s.round else s.gaps
    summarizer = pipeline.module("agents.summarizer")
    out = summarizer.run_summarizer(SummarizerIn(facts=current))
    result = summarizer.build_summary(out, source, gaps, s.contradictions)
    with _locks[sid]:
        _add(repo, "outputs", sid, "summary", result)
        s.gaps = gaps
        s.state = State.RENDERED
        _save(repo, s)
