"""The state machine against stubbed agents. Other test modules reuse Stubs."""

import sys
from datetime import datetime
from types import SimpleNamespace as NS

import pytest

from app import orchestrator as orch
from app.db import InMemoryRepo
from app.ingest import pipeline, portal
from app.models import (
    AnswerSubmission, ClinicalFact, CompletenessOut, ExtractorOut, FollowUpQuestion, Gap,
    QuestionGenOut, ReconcilerOut, RedFlagResult, RelevanceOut, SessionState as State,
    SourceMessage, SummarizerOut, Summary, UploadRequest,
)

FIELDS = [f"subjective.f{i}" for i in range(40)]


class Stubs:
    """Installs every agent module. The question generator is adversarial: it returns 8,
    repeats everything already asked, reuses ids and never runs dry."""

    def __init__(self, monkeypatch, parsers=True):
        self.calls: list[tuple[str, str]] = []  # (step, message id)
        self.generated = 0
        modules = {
            "classifiers.relevance": NS(LLMRelevanceClassifier=lambda: NS(
                classify=lambda i: RelevanceOut(health_relevant=i.chat_title != "recipes"))),
            "agents.safety": NS(run_safety=self.safety),
            "agents.extractor": NS(run_extractor=self.extractor),
            "agents.reconciler": NS(run_reconciler=lambda i: ReconcilerOut(facts=i.facts, contradictions=[])),
            "agents.completeness": NS(run_completeness=self.completeness),
            "agents.question_gen": NS(run_question_gen=self.question_gen),
            "agents.summarizer": NS(
                run_summarizer=lambda i: SummarizerOut(subjective=[], patient_notes=[]),
                build_summary=lambda out, messages, gaps, contradictions, flags: Summary(
                    **dict(out), open_gaps=gaps, contradictions=contradictions, red_flags=flags,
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

    def safety(self, i):
        self.calls.append(("screen", i.message.id))
        text = i.message.text
        flag = ("emergency" if "chest pain right now" in text
                else "historical" if "had chest pain" in text else "none")
        return RedFlagResult(flag_class=flag, message_id=i.message.id)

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
    return orch.answer(repo, sid, [
        AnswerSubmission(question_id=i, terminal=terminal) if terminal
        else AnswerSubmission(question_id=i, value=value) for i in open_ids
    ])


TEXT = "skin|itchy rash\nskin|on my elbow\nrecipes|I have chest pain right now"


@pytest.mark.skip(reason="red-flag screening is disabled (2026-12-05)")
def test_screen_precedes_extraction_and_skips_deselected(stubs):
    repo = InMemoryRepo()
    sid, out = start(repo, TEXT)
    assert out.state == State.QUESTIONING
    # Screens run in parallel, so only their set is fixed; all finish before extraction.
    assert sorted(stubs.calls[:2]) == [("screen", "m0"), ("screen", "m1")]
    assert stubs.calls[2:] == [("extract", "m0"), ("extract", "m1")]
    assert [m.id for m in orch.messages(repo, orch.load(repo, sid))] == ["m0", "m1"]

    stubs.calls.clear()
    reply(repo, sid)
    steps = [step for step, _ in stubs.calls]
    assert steps == ["screen"] * 5 + ["extract"] * 5  # only the new messages
    assert {i for s, i in stubs.calls if s == "screen"} == {i for s, i in stubs.calls if s == "extract"}


def test_same_upload_twice(stubs):
    repo = InMemoryRepo()
    first, second = start(repo, TEXT)[0], start(repo, TEXT)[0]
    assert len(orch.facts(repo, first)) == len(orch.facts(repo, second)) == 2


@pytest.mark.skip(reason="red-flag screening is disabled (2026-12-05)")
def test_emergency_at_ingest_ends_intake(stubs):
    repo = InMemoryRepo()
    sid, out = start(repo, "skin|I have chest pain right now\nskin|rash")
    assert out.state == State.ESCALATED and out.escalation.escalated
    assert sorted(i for s, i in stubs.calls if s == "screen") == ["m0", "m1"]  # all, despite the hit
    assert "911" in out.escalation.message and "<!--" not in out.escalation.message
    assert "extract" not in [s for s, _ in stubs.calls]
    assert orch.batch(repo, sid).questions == [] and orch.summary(repo, sid) is None


@pytest.mark.skip(reason="red-flag screening is disabled (2026-12-05)")
def test_emergency_in_answer_ends_intake(stubs):
    repo = InMemoryRepo()
    sid, _ = start(repo, "skin|rash")
    stubs.calls.clear()
    out = reply(repo, sid, "I have chest pain right now")
    assert out.state == State.ESCALATED
    assert "extract" not in [s for s, _ in stubs.calls]
    assert orch.batch(repo, sid).questions == [] and len(orch.answers(repo, sid)) == 5


@pytest.mark.skip(reason="red-flag screening is disabled (2026-12-05)")
def test_screen_failure_after_an_emergency_keeps_it(stubs, monkeypatch):
    def safety(i):
        if i.message.id == "m1":
            raise RuntimeError("down")
        return stubs.safety(i)

    monkeypatch.setattr(sys.modules["app.agents.safety"], "run_safety", safety)
    _, out = start(InMemoryRepo(), "skin|I have chest pain right now\nskin|rash\nskin|itch")
    assert out.state == State.ESCALATED
    assert sorted(stubs.calls) == [("screen", "m0"), ("screen", "m2")]


@pytest.mark.skip(reason="red-flag screening is disabled (2026-12-05)")
def test_screen_failure_without_an_emergency_raises(stubs, monkeypatch):
    def safety(i):
        if i.message.id == "m1":
            raise RuntimeError("down")
        return stubs.safety(i)

    monkeypatch.setattr(sys.modules["app.agents.safety"], "run_safety", safety)
    with pytest.raises(RuntimeError, match="down"):
        start(InMemoryRepo(), "skin|rash\nskin|itch\nskin|dry")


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


@pytest.mark.skip(reason="red-flag screening is disabled (2026-12-05)")
def test_historical_is_flagged_only(stubs):
    _, out = start(InMemoryRepo(), "skin|I had chest pain in March")
    assert out.state == State.QUESTIONING and not out.escalation.escalated
    assert [f.flag_class for f in out.escalation.red_flags] == ["historical"]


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
    assert sizes == [5, 5, 5, 5] and out.state == State.RENDERED
    asked = orch.questions(repo, sid)
    assert len({q.text for q in asked}) == len({q.target_field_ids[0] for q in asked}) == 20
    assert orch.summary(repo, sid).open_gaps


def test_question_cap_below_round_cap(stubs, monkeypatch):
    monkeypatch.setattr(orch, "MAX_QUESTIONS", 7)
    repo = InMemoryRepo()
    sid, out = start(repo, "skin|rash")
    while out.state == State.QUESTIONING:
        out = reply(repo, sid)
    assert len(orch.questions(repo, sid)) == 7


def test_round_cap_below_question_cap(stubs, monkeypatch):
    monkeypatch.setattr(orch, "MAX_BATCH", 2)
    repo = InMemoryRepo()
    sid, out = start(repo, "skin|rash")
    while out.state == State.QUESTIONING:
        out = reply(repo, sid)
    assert orch.load(repo, sid).round == 4 and len(orch.questions(repo, sid)) == 8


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


@pytest.mark.skip(reason="red-flag screening is disabled (2026-12-05)")
def test_screen_failure_saves_nothing_and_failed_extraction_resumes(stubs, monkeypatch):
    def boom(_):
        raise RuntimeError("down")

    repo = InMemoryRepo()
    sid = orch.create(repo, UploadRequest(source="paste", pasted_text="skin|rash"), None).session_id
    agents = sys.modules["app.agents.safety"], sys.modules["app.agents.extractor"]
    monkeypatch.setattr(agents[0], "run_safety", boom)
    with pytest.raises(RuntimeError):
        orch.select(repo, sid, ["skin"])
    assert orch.load(repo, sid).state == State.INGESTED and not stubs.calls

    monkeypatch.setattr(agents[0], "run_safety", stubs.safety)
    monkeypatch.setattr(agents[1], "run_extractor", boom)
    with pytest.raises(RuntimeError):
        orch.select(repo, sid, ["skin"])
    assert orch.load(repo, sid).state == State.SCREENED
    monkeypatch.setattr(agents[1], "run_extractor", stubs.extractor)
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
