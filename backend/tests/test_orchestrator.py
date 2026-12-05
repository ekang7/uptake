"""The state machine against stubbed agents. Other test modules reuse Stubs."""

import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Event
from types import SimpleNamespace as NS

import pytest

from app import orchestrator as orch
from app.db import InMemoryRepo
from app.ingest import pipeline, portal
from app.models import (
    AnswerSubmission, ClinicalFact, CompletenessOut, ExtractorOut, FollowUpQuestion, Gap,
    QuestionGenOut, ReconcilerOut, RelevanceOut, SessionState as State,
    SourceMessage, SummarizerOut, Summary, UploadRequest,
)

FIELDS = [f"subjective.f{i}" for i in range(40)]


class Stubs:
    """Installs every agent module. The question generator is adversarial: it returns 8,
    repeats everything already asked, reuses ids and never runs dry."""

    def __init__(self, monkeypatch, parsers=True):
        monkeypatch.setattr(orch, "_submit", lambda job, *args: job(*args))
        self.calls: list[tuple[str, str]] = []  # (step, message id)
        self.generated = 0
        modules = {
            "classifiers.relevance": NS(LLMRelevanceClassifier=lambda: NS(
                classify=lambda i: RelevanceOut(health_relevant=i.chat_title != "recipes"))),
            "agents.extractor": NS(run_extractor=self.extractor),
            "agents.reconciler": NS(run_reconciler=lambda i: ReconcilerOut(facts=i.facts, contradictions=[])),
            "agents.completeness": NS(run_completeness=self.completeness),
            "agents.question_gen": NS(run_question_gen=self.question_gen),
            "agents.summarizer": NS(
                run_summarizer=lambda i: SummarizerOut(subjective=[], patient_notes=[]),
                build_summary=lambda out, messages, gaps, contradictions: Summary(
                    **dict(out), open_gaps=gaps, contradictions=contradictions,
                    provenance={"chats": []})),
            "timeline": NS(build_timeline=lambda facts: []),
            "validators": NS(order_batch=lambda qs: sorted(
                qs, key=lambda q: ("smoke" in q.text, q.priority))),
            "export": NS(export_pdf=lambda *a: b"%PDF-stub", export_json=lambda *a: "{}"),
        }
        if parsers:  # "title|text" per line
            modules["ingest.paste"] = NS(parse=self.parse)
        for name, module in modules.items():
            monkeypatch.setitem(sys.modules, f"app.{name}", module)

    def parse(self, text, day=None):
        out = []
        for i, line in enumerate(text.splitlines()):
            chat, body = line.split("|")
            out.append(SourceMessage(id=f"m{i}", source="paste", chat_id=chat, chat_title=chat,
                                     role="user", timestamp=None, text=body))
        return out

    def extractor(self, i):
        self.calls += [("extract", m.id) for m in i.messages]
        return ExtractorOut(facts=[ClinicalFact(
            id=f"fact-{m.id}", category="symptom", name="rash", negated=False, subject="self",
            asserted_by="patient", certainty="confirmed",
            evidence=[{"chat_id": m.chat_id, "message_id": m.id, "quote": m.text}],
        ) for m in i.messages])

    def completeness(self, i):
        closed = {f for a in i.answers for f in a.field_ids}
        return CompletenessOut(gaps=[Gap(field_id=f, reason="missing") for f in FIELDS if f not in closed])

    def question_gen(self, i):
        fresh = []
        for gap in i.gaps[:8]:
            self.generated += 1
            fresh.append(FollowUpQuestion(
                id="q", kind="form_filling", text=f"Question {self.generated}?", answer_type="free_text",
                target_field_ids=[gap.field_id], clinical_rationale="r", priority=3))
        # Repeats: verbatim, and a reworded one on a field already asked.
        reworded = [q.model_copy(update={"text": q.text + " again"}) for q in i.asked]
        return QuestionGenOut(questions=[*i.asked, *reworded, *fresh])


@pytest.fixture
def stubs(monkeypatch):
    return Stubs(monkeypatch)


def start(repo, text, chats=("skin",)):
    sid = orch.create(repo, UploadRequest(source="paste", pasted_text=text), None).session_id
    return sid, orch.select(repo, sid, list(chats))


def reply(repo, sid, value="fine", terminal=None):
    open_ids = [q.id for q in orch.batch(repo, sid).questions]
    orch.answer(repo, sid, [
        AnswerSubmission(question_id=i, terminal=terminal) if terminal
        else AnswerSubmission(question_id=i, value=value) for i in open_ids
    ])
    return orch.status(orch.load(repo, sid))


TEXT = "skin|itchy rash\nskin|on my elbow\nrecipes|pancakes"


def test_extraction_skips_deselected_and_takes_only_new_messages(stubs):
    repo = InMemoryRepo()
    sid, out = start(repo, TEXT)
    assert out.state == State.QUESTIONING
    assert stubs.calls == [("extract", "m0"), ("extract", "m1")]
    assert [m.id for m in orch.messages(repo, orch.load(repo, sid))] == ["m0", "m1"]

    stubs.calls.clear()
    q = orch.batch(repo, sid).questions[0]
    orch.answer(repo, sid, [AnswerSubmission(question_id=q.id, value="fine")])
    assert [step for step, _ in stubs.calls] == ["extract"]  # only the new message
    assert orch.batch(repo, sid).remaining_in_batch == 2


def test_same_upload_twice(stubs):
    repo = InMemoryRepo()
    first, second = start(repo, TEXT)[0], start(repo, TEXT)[0]
    assert len(orch.facts(repo, first)) == len(orch.facts(repo, second)) == 2


def test_retry_after_a_partly_saved_answer_batch(stubs, monkeypatch):
    repo = InMemoryRepo()
    sid, _ = start(repo, "skin|rash")
    real_add, saved = repo.add, []

    def flaky(table, row):
        if table == "answers" and len(saved) == 1:
            raise ConnectionError("db dropped")
        real_add(table, row)
        if table == "answers":
            saved.append(row)

    monkeypatch.setattr(repo, "add", flaky)
    with pytest.raises(ConnectionError):
        reply(repo, sid, "fine")
    monkeypatch.setattr(repo, "add", real_add)
    # The retry replaces what the failed attempt saved.
    reply(repo, sid, "itchy at night")
    portal = {m.id: m for m in orch.messages(repo, orch.load(repo, sid)) if m.source == "portal"}
    given = orch.answers(repo, sid)
    assert len(given) == len(portal) == 3
    assert all(a.value == "itchy at night" and "itchy at night" in portal[a.message_id].text for a in given)


def test_answered_contradiction_is_not_reasked(stubs, monkeypatch):
    def completeness(i):
        gaps = stubs.completeness(i).gaps
        # The reconciler keeps the contradiction even after the patient answers.
        return CompletenessOut(gaps=[Gap(field_id=FIELDS[0], reason="contradictory"), *gaps[1:]])

    monkeypatch.setattr(sys.modules["app.agents.completeness"], "run_completeness", completeness)
    repo = InMemoryRepo()
    sid, _ = start(repo, "skin|rash")
    assert FIELDS[0] in orch.questions(repo, sid)[0].target_field_ids
    reply(repo, sid)
    later = orch.questions(repo, sid)[3:]
    assert later and all(FIELDS[0] not in q.target_field_ids for q in later)
    assert Gap(field_id=FIELDS[0], reason="contradictory") in orch.load(repo, sid).gaps


def test_priority_wins_overlaps_then_batch_order(stubs, monkeypatch):
    def question(text, field, priority):
        return FollowUpQuestion(id="q", kind="form_filling", text=text, answer_type="free_text",
                                target_field_ids=[FIELDS[field]], clinical_rationale="r",
                                priority=priority)

    out = QuestionGenOut(questions=[
        question("low?", 0, 5), question("smoke?", 1, 1), question("high?", 0, 1),
        question("mid?", 2, 3),
    ])
    monkeypatch.setattr(sys.modules["app.agents.question_gen"], "run_question_gen", lambda i: out)
    repo = InMemoryRepo()
    sid, _ = start(repo, "skin|rash")
    assert [q.text for q in orch.batch(repo, sid).questions] == ["high?", "mid?", "smoke?"]


def test_mixed_timestamps_are_normalized(stubs, monkeypatch):
    def parse(text, day=None):
        stamps = ["2026-01-02T00:00:00", "2026-01-01T00:00:00Z"]
        return [m.model_copy(update={"timestamp": datetime.fromisoformat(t)})
                for m, t in zip(stubs.parse(text), stamps)]

    monkeypatch.setattr(sys.modules["app.ingest.paste"], "parse", parse)
    repo = InMemoryRepo()
    sid, out = start(repo, "a|rash\na|itch", ["a"])
    assert out.state == State.QUESTIONING
    assert all(m.timestamp.tzinfo for m in orch.messages(repo, orch.load(repo, sid)))


@pytest.mark.parametrize("terminal", [None, "dont_know"])
def test_budgets_and_no_reasks(stubs, terminal):
    repo = InMemoryRepo()
    sid, out = start(repo, "skin|rash")
    sizes = []
    while out.state == State.QUESTIONING:
        sizes.append(len(orch.batch(repo, sid).questions))
        stubs.calls.clear()
        out = reply(repo, sid, terminal=terminal)
        assert ("extract" in [s for s, _ in stubs.calls]) == (terminal is None)
    assert sizes == [3, 3, 3, 3, 3, 3, 2] and out.state == State.RENDERED
    asked = orch.questions(repo, sid)
    assert len({q.text for q in asked}) == len({q.target_field_ids[0] for q in asked}) == 20
    assert orch.summary(repo, sid).open_gaps


def test_separate_budgets_and_form_questions_first(stubs, monkeypatch):
    monkeypatch.setattr(orch, "MAX_FORM_QUESTIONS", 4)
    monkeypatch.setattr(orch, "MAX_EXTRA_QUESTIONS", 6)
    slots = []

    def generate(i):
        slots.append((i.form_slots, i.extra_slots))
        forms = stubs.question_gen(i).questions
        extras = [FollowUpQuestion(
            id="q", kind="context_enriching", text=f"Extra {len(slots)}.{n}?",
            answer_type="free_text", clinical_rationale="r", priority=1,
        ) for n in range(5)]
        return QuestionGenOut(questions=extras + forms)

    monkeypatch.setattr(sys.modules["app.agents.question_gen"], "run_question_gen", generate)
    repo = InMemoryRepo()
    sid, out = start(repo, "skin|rash")
    while out.state == State.QUESTIONING:
        out = reply(repo, sid)
    assert slots == [(3, 0), (1, 2), (0, 3), (0, 1)]
    assert [q.kind for q in orch.questions(repo, sid)] == ["form_filling"] * 4 + ["context_enriching"] * 6


def test_answers_save_while_speculation_is_in_flight(stubs, monkeypatch):
    entered, release = Event(), Event()

    def generate(i):
        if i.asked and not entered.is_set():
            entered.set()
            assert release.wait(5)
        return stubs.question_gen(i)

    monkeypatch.setattr(sys.modules["app.agents.question_gen"], "run_question_gen", generate)
    repo = InMemoryRepo()
    jobs = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        monkeypatch.setattr(orch, "_submit", lambda job, *args: jobs.append(pool.submit(job, *args)))
        sid, _ = start(repo, "skin|rash")
        try:
            assert entered.wait(5)
            assert pool.submit(reply, repo, sid).result(timeout=2).state == State.QUESTIONING
            batch = orch.batch(repo, sid)
            assert batch.working and batch.remaining_in_batch == 0 and not batch.questions
            assert len(batch.history) == 3
            assert stubs.calls == [("extract", "m0")]
        finally:
            release.set()
        jobs[0].result(timeout=5)
        assert orch.batch(repo, sid).remaining_in_batch == 3
        assert len(stubs.calls) == 4


@pytest.mark.parametrize("closed_count", [1, 3])
def test_ready_batch_promotes_without_waiting_and_drops_newly_closed_gaps(stubs, monkeypatch, closed_count):
    def extract(i):
        out = stubs.extractor(i)
        for f in out.facts:
            if "covered while waiting" in f.evidence[0].quote:
                f.field_ids = FIELDS[3:3 + closed_count]
        return out

    def completeness(i):
        covered = {field for fact in i.facts for field in fact.field_ids}
        return CompletenessOut(gaps=[g for g in stubs.completeness(i).gaps if g.field_id not in covered])

    monkeypatch.setattr(sys.modules["app.agents.extractor"], "run_extractor", extract)
    monkeypatch.setattr(sys.modules["app.agents.completeness"], "run_completeness", completeness)
    jobs = []
    monkeypatch.setattr(orch, "_submit", lambda job, *args: jobs.append(lambda: job(*args)))
    repo = InMemoryRepo()
    sid, _ = start(repo, "skin|rash")
    jobs.pop(0)()  # prepare while the first batch is open
    first = orch.batch(repo, sid)
    pending = orch.load(repo, sid).pending
    assert len(pending) == 3 and len(orch.questions(repo, sid)) == 3
    orch.answer(repo, sid, [AnswerSubmission(question_id=first.questions[0].id, value="covered while waiting")])
    jobs.pop(0)()  # commit the fact while later questions in the first batch are open
    reply(repo, sid)
    assert [q.id for q in orch.batch(repo, sid).questions] == pending[closed_count:]
    assert [q.id for q in orch.questions(repo, sid)][3:] == pending[closed_count:]
    assert orch.load(repo, sid).unextracted  # the POST didn't wait for the last answers
    if closed_count == 3:
        assert orch.batch(repo, sid).working
        jobs.pop(0)()
        assert {f for q in orch.questions(repo, sid)[3:] for f in q.target_field_ids} == set(FIELDS[6:9])


def test_failed_background_jobs_resume_on_get_or_duplicate_post(stubs, monkeypatch):
    monkeypatch.setattr(orch, "MAX_FORM_QUESTIONS", 3)
    monkeypatch.setattr(orch, "MAX_EXTRA_QUESTIONS", 0)
    jobs = []
    monkeypatch.setattr(orch, "_submit", lambda job, *args: jobs.append(lambda: job(*args)))
    repo = InMemoryRepo()
    sid, _ = start(repo, "skin|rash")

    def boom(_):
        raise RuntimeError("down")

    completeness = sys.modules["app.agents.completeness"]
    monkeypatch.setattr(completeness, "run_completeness", boom)
    jobs.pop(0)()
    assert orch.load(repo, sid).pending is None
    assert orch.batch(repo, sid).working and len(jobs) == 1
    monkeypatch.setattr(completeness, "run_completeness", stubs.completeness)
    jobs.pop(0)()

    submitted = [AnswerSubmission(question_id=q.id, value="fine") for q in orch.batch(repo, sid).questions]
    assert orch.answer(repo, sid, submitted).state == State.COMPLETE
    assert orch.summary(repo, sid) is None
    extractor = sys.modules["app.agents.extractor"]
    monkeypatch.setattr(extractor, "run_extractor", boom)
    jobs.pop(0)()
    assert len(orch.load(repo, sid).unextracted) == 3
    assert orch.answer(repo, sid, submitted).state == State.COMPLETE and len(jobs) == 1
    monkeypatch.setattr(extractor, "run_extractor", stubs.extractor)
    jobs.pop(0)()
    assert orch.batch(repo, sid).state == State.RENDERED
    assert len(orch.answers(repo, sid)) == 3


def test_opt_out_sent_as_a_value_is_terminal(stubs):
    repo = InMemoryRepo()
    sid, _ = start(repo, "skin|rash")
    reply(repo, sid, "not sure")
    assert {a.terminal for a in orch.answers(repo, sid)} == {"dont_know"}


@pytest.mark.parametrize("kind, good, text, bad", [
    ("yes_no", False, "No", "no"),
    ("scale", 0, "0 out of 10", 11),
    ("choice", ["a", "b"], "a, b", "c"),
    ("date", "2026-01-02", "2026-01-02", "last week"),
])
def test_answer_values_match_the_question(kind, good, text, bad):
    q = FollowUpQuestion(id="q", kind="form_filling", text="Q?", answer_type=kind,
                         choices=["a", "b"], clinical_rationale="r", priority=1)
    message = portal.answer_message("s", q, AnswerSubmission(question_id="q", value=good))
    assert message.text == f"Q?\nMy answer:\n{text}"
    with pytest.raises(ValueError):
        portal.answer_message("s", q, AnswerSubmission(question_id="q", value=bad))


def test_failed_extraction_resumes(stubs, monkeypatch):
    def boom(_):
        raise RuntimeError("down")

    repo = InMemoryRepo()
    sid = orch.create(repo, UploadRequest(source="paste", pasted_text="skin|rash"), None).session_id
    extractor = sys.modules["app.agents.extractor"]
    monkeypatch.setattr(extractor, "run_extractor", boom)
    with pytest.raises(RuntimeError):
        orch.select(repo, sid, ["skin"])
    assert orch.load(repo, sid).state == State.SELECTED
    monkeypatch.setattr(extractor, "run_extractor", stubs.extractor)
    assert orch.select(repo, sid, ["skin"]).state == State.QUESTIONING


def test_changed_fact_is_appended(stubs):
    repo = InMemoryRepo()
    sid, _ = start(repo, "skin|rash")
    (fact,) = orch.facts(repo, sid)
    orch._save_facts(repo, sid, [fact.model_copy(update={"superseded_by": "x"})])
    orch._save_facts(repo, sid, orch.facts(repo, sid))  # unchanged: no new row
    assert orch.facts(repo, sid)[0].superseded_by == "x"
    assert len(repo.query("facts", orch.Row, session_id=sid)) == 2


def test_chats_are_extracted_oldest_first():
    def message(chat, day):
        return SourceMessage(id=chat, source="claude", chat_id=chat, chat_title=chat, role="user",
                             timestamp=day and f"2026-01-0{day}T00:00:00Z", text="x")

    chats = pipeline.by_chat([message("undated", None), message("late", 3), message("early", 1)])
    assert [c[0].chat_id for c in chats] == ["early", "late", "undated"]
