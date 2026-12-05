import asyncio
from datetime import UTC, datetime
from decimal import Decimal

import httpx2 as httpx
import pytest

from app import llm
from app import orchestrator as flow
from app.agents import safety
from app.agents.extractor import ExtractionResult
from app.agents.question_gen import QuestionRound
from app.agents.reconciler import ReconciliationResult
from app.api import create_app
from app.db import MemoryDatabase
from app.llm import CompletionError
from app.models import ClinicalFact, FactEvidence, FollowUpQuestion, Gap, SafetyResult
from app.outputs import IntakeOutput, PatientView
from app.pipeline import ProcessedSelection
from intake_demo import IDENTITIES, PATIENT, PROVIDER, RECORDINGS, bearer

NOW = datetime(2026, 1, 2, tzinfo=UTC)
NAME = "patient_information.patient_details.name"


def test_recorded_interactive_intake(monkeypatch):
    repo = MemoryDatabase()
    budget = llm.Budget(Decimal("1"), Decimal("8"), Decimal("40"))
    calls = set()
    complete = llm.complete

    def check_budget(agent, *args, **kwargs):
        assert kwargs["budget"] is budget
        calls.add(agent)
        return complete(agent, *args, **kwargs)

    monkeypatch.setattr(llm, "complete", check_budget)
    app = create_app(test_repository=repo, test_identities=IDENTITIES, replay=RECORDINGS, screened_at=NOW, budget=budget)
    safety = flow.run_safety
    attempts = []

    def fail_once(messages, **kwargs):
        attempts.append(messages)
        if len(attempts) == 1:
            raise CompletionError("Synthetic outage")
        return safety(messages, **kwargs)

    monkeypatch.setattr(flow, "run_safety", fail_once)

    async def scenario():
        transport = httpx.ASGITransport(app=app)
        async with (
            httpx.AsyncClient(transport=transport, base_url="http://test", headers=bearer("demo-patient")) as client,
            httpx.AsyncClient(transport=transport, base_url="http://test", headers=bearer("demo-stranger")) as stranger,
        ):
            response = await client.post(
                "/api/intake", content=(RECORDINGS / "conversations.json").read_bytes(),
                headers={"content-type": "application/octet-stream"},
            )
            assert response.status_code == 201
            session_id = response.json()["session_id"]
            path = f"/api/intake/{session_id}"
            repo.provider_access.add((session_id, PROVIDER.id))
            provider = bearer("demo-provider")
            selection = {"chat_ids": ["itch"]}
            assert (await stranger.post(f"{path}/state", json=selection)).status_code == 404
            response = await client.post(f"{path}/state", json=selection)
            assert response.status_code == 200, response.text
            initial = response.json()
            assert initial["state"] == "QUESTIONING"
            assert initial["round"] == 1
            assert initial["answer_options"]["prefer_not_to_say"] == "Prefer not to say"
            assert [question["answer_type"] for question in initial["questions"]] == [
                "free_text", "scale", "choice", "yes_no", "date",
            ]
            assert (await client.get(f"{path}/outputs")).status_code == 409
            assert (await client.post(f"{path}/outputs", json=selection)).status_code == 409
            assert (await client.post(f"{path}/approval", headers=provider)).status_code == 409
            body = {"round": 1, "answers": [
                {"question_id": question["id"], "value": value}
                for question, value in zip(initial["questions"], ["Synthetic Patient", 0, "Evening", False, "1990-01-02"])
            ]}
            invalid_skip = [dict(answer) for answer in body["answers"]]
            invalid_skip[3] = {"question_id": invalid_skip[3]["question_id"], "status": "dont_know", "own_words": True}
            assert (await client.post(f"{path}/answers", json={"round": 1, "answers": invalid_skip})).status_code == 400
            assert (await stranger.post(f"{path}/answers", json=body)).status_code == 404
            assert (await client.post(f"{path}/answers", json=body)).status_code == 503
            assert (await client.get(f"{path}/state")).json() == initial

            replies = await asyncio.gather(*[client.post(f"{path}/answers", json=body) for _ in range(2)])
            assert sorted(reply.status_code for reply in replies) == [200, 409]
            assert len(attempts) == 2
            assert attempts[0] == attempts[1]
            assert attempts[1][0].source == "uptake"
            next_round = (await client.get(f"{path}/state")).json()
            assert next_round["state"] == "QUESTIONING"
            assert next_round["round"] == 2
            assert len(next_round["questions"]) == 1
            skip = {"round": 2, "answers": [{"question_id": "q2-1", "status": "prefer_not_to_say"}]}
            assert (await client.post(f"{path}/answers", json=skip)).status_code == 200
            final = (await client.get(f"{path}/state")).json()
            assert final["state"] == "RENDERED"
            assert final["questions"] == []
            assert (await client.post(f"{path}/state", json=selection)).json() == final
            assert (await stranger.get(f"{path}/outputs")).status_code == 404
            output = (await client.get(f"{path}/outputs")).json()
            assert output["patient_view"] == final["result"]
            assert NAME not in {gap["field_id"] for gap in output["summary"]["open_gaps"]}
            assert (await client.get(f"{path}/approval")).json() == {"approved_at": None}
            assert (await stranger.post(f"{path}/approval")).status_code == 403
            approvals = await asyncio.gather(*[client.post(f"{path}/approval", headers=provider) for _ in range(2)])
            assert all(reply.status_code == 200 for reply in approvals)
            approval = approvals[0].json()
            assert approval["approved_at"]
            assert approvals[1].json() == (await client.get(f"{path}/approval")).json() == approval
            assert (await client.get(f"{path}/state")).json() == final
            assert (await client.get(f"{path}/exports/json")).json() == output
            assert [action for sid, actor, action, _ in repo.access_audit if (sid, actor) == (session_id, PATIENT.id)] == [
                "read_patient_summary", "read_patient_summary", "read_patient_summary",
                "read_output", "read_approval", "read_approval", "read_patient_summary", "export_json",
            ]

    asyncio.run(scenario())
    assert {"classifier", "safety", "extraction", "completeness", "question_generation", "summarization"} <= calls
    assert budget.spent_usd == 0


def question(field, *, priority=1, text=None, answer_type="free_text", choices=None):
    return FollowUpQuestion(
        id="model-id", kind="form_filling", text=text or f"What about {field}?", answer_type=answer_type,
        choices=choices, target_field_ids=[field], priority=priority,
        clinical_rationale="Provider only", evidence_snippets=[], sources=[],
    )


@pytest.fixture
def stubs(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Unexpected agent call")

    for name in ("run_completeness", "run_question_generation", "run_safety", "run_extraction", "run_reconciliation"):
        monkeypatch.setattr(flow, name, unexpected)

    def render(input, **kwargs):
        return IntakeOutput(
            summary={
                "fields": [], "open_gaps": input.open_gaps, "contradictions": [],
                "red_flags": [], "provenance": [],
            },
            patient_view=PatientView(
                concerns=[], questions_and_goals=[], patient_reported_measurements_and_results=[],
                ai_suggestions_and_researched_conditions=[],
            ),
            timeline=[], facts=[],
        )

    monkeypatch.setattr(flow, "run_summarization", render)
    return flow.Orchestrator(screened_at=NOW)


def processed():
    return ProcessedSelection(
        state="EXTRACTED", messages=[flow.portal_message("uptake-portal", "portal-q1-1", "Original text", NOW)],
        safety=SafetyResult(), escalation=[], extraction=ExtractionResult(facts=[], raw_records=[]),
        reconciliation=ReconciliationResult(facts=[]),
    )


@pytest.mark.parametrize(("cap", "asked", "rounds"), [(20, 20, 4), (7, 7, 2)])
def test_round_and_total_caps(monkeypatch, stubs, cap, asked, rounds):
    monkeypatch.setattr(flow, "MAX_QUESTIONS", cap)
    original = processed()
    fields = [f"field.{index}" for index in range(6)]
    closed = Gap(field_id="closed", reason="missing", current_evidence=[], terminal_answer_status="dont_know")
    gaps = [closed] + [Gap(field_id=field, reason="vague", current_evidence=[]) for field in fields]
    events = []

    def check(input, **kwargs):
        events.append("check")
        assert input.transcript == original.messages
        assert len(input.messages) == len(input.answers)
        return gaps

    def generate(input, **kwargs):
        events.append("questions")
        assert input.gaps == gaps[1:]
        count = events.count("questions")
        return QuestionRound(questions=[
            question("closed"),
            question(fields[0], text=f"Top priority {count}?"),
            question(fields[0], priority=2, text=f"Duplicate target {count}?"),
            *(question(field, priority=3, text=f"What about {field} in round {count}?") for field in fields),
        ], raw_count=9)

    def screen(messages, **kwargs):
        events.append("safety")
        assert all(message.chat_id == "uptake-portal-portal" for message in messages)
        return SafetyResult()

    def extract(input, **kwargs):
        assert events[-1] == "safety"
        assert 0 < len(input.messages) <= 5
        assert all(message.text == "Some answer" for message in input.messages)
        events.append("extract")
        message = input.messages[0]
        fact = ClinicalFact(
            id="model-fact", category="symptom", name="itch", attributes={}, negated=False,
            subject="self", asserted_by="patient", certainty="confirmed", reported_at=message.timestamp,
            evidence=[FactEvidence(message_id=message.id, chat_id=message.chat_id, quote=message.text)],
        )
        return ExtractionResult(facts=[fact], raw_records=[])

    def reconcile(input, **kwargs):
        assert events[-1] == "extract"
        events.append("reconcile")
        assert [fact.id for fact in input.facts] == [
            f"portal-fact-{i}-0" for i in range(1, events.count("reconcile") + 1)
        ]
        return ReconciliationResult(facts=input.facts)

    monkeypatch.setattr(flow, "run_completeness", check)
    monkeypatch.setattr(flow, "run_question_generation", generate)
    monkeypatch.setattr(flow, "run_safety", screen)
    monkeypatch.setattr(flow, "run_extraction", extract)
    monkeypatch.setattr(flow, "run_reconciliation", reconcile)

    state = stubs.start(["selected"], original)
    for i in range(1, rounds + 1):
        assert state.state == "QUESTIONING"
        batch = state.batches[-1]
        assert batch[0].text == f"Top priority {i}?"
        assert len({q.target_field_ids[0] for q in batch}) == len(batch) == min(5, cap - 5 * (i - 1))
        state = stubs.submit(state, flow.AnswerBatch(round=i, answers=[
            {"question_id": q.id, "value": "Some answer"} for q in reversed(batch)
        ]))
    assert state.state == "RENDERED"
    assert len(state.answers) == asked
    assert len(state.batches) == rounds
    assert events.count("questions") == rounds
    assert events[-4:] == ["safety", "extract", "reconcile", "check"]
    assert state.result.summary.open_gaps == gaps
    assert state.messages[0].id == "portal-q1-1-portal"
    assert [answer.message_id for answer in state.answers] == [message.id for message in state.messages]
    by_id = {message.id: message for message in state.messages}
    for fact in state.facts:
        item, = fact.evidence
        assert item.quote == by_id[item.message_id].text
        assert item.chat_id == by_id[item.message_id].chat_id


@pytest.mark.parametrize("reason", ["sufficient", "closed", "no_candidates", "only_duplicate"])
def test_completion_and_question_exhaustion(monkeypatch, stubs, reason):
    status = "not_applicable" if reason == "closed" else None
    gaps = [] if reason == "sufficient" else [
        Gap(field_id=NAME, reason="missing", current_evidence=[], terminal_answer_status=status),
    ]
    monkeypatch.setattr(flow, "run_completeness", lambda *args, **kwargs: gaps)
    if reason == "no_candidates":
        monkeypatch.setattr(flow, "run_question_generation", lambda *args, **kwargs: QuestionRound(questions=[], raw_count=0))
    if reason == "only_duplicate":
        existing = flow.InteractiveIntake(
            selection=["selected"], state="EXTRACTED", transcript=[], safety=SafetyResult(),
            batches=[[question(NAME)]],
        )
        monkeypatch.setattr(flow, "run_question_generation", lambda *args, **kwargs: QuestionRound(
            questions=[question(NAME)], raw_count=1,
        ))
        state = stubs._check(existing, ReconciliationResult(facts=[]))
    else:
        state = stubs.start(["selected"], processed())
    assert state.state == "RENDERED"
    assert state.result.summary.open_gaps == gaps


def test_escalation_is_terminal_and_keeps_answer_provenance(monkeypatch, stubs):
    original = processed()
    early = original.model_copy(update={"state": flow.SessionState.ESCALATED})
    assert stubs.start(["selected"], early).state == "ESCALATED"

    active = flow.InteractiveIntake(
        selection=["selected"], state="QUESTIONING", transcript=original.messages, safety=SafetyResult(),
        batches=[[question(NAME, text="Is your chest hurting right now?", answer_type="yes_no")]],
    )

    def complete(agent, input, output, **kwargs):
        assert agent == "safety"
        assert input.message.text == "Yes"
        assert input.previous_message.role == "assistant"
        assert input.previous_message.text == active.batches[0][0].text
        return output(findings=[{"category": "chest_pain", "status": "escalated", "quote": "Yes"}])

    monkeypatch.setattr(llm, "complete", complete)
    monkeypatch.setattr(flow, "run_safety", safety.run_safety)
    answers = flow.AnswerBatch(round=1, answers=[{"question_id": "model-id", "value": True}])
    state = stubs.submit(active, answers)
    assert state.state == "ESCALATED"
    assert state.result is None
    assert state.safety.flags[0].evidence.message_id == state.answers[0].message_id == state.messages[0].id
    assert not active.answers
    with pytest.raises(flow.StaleBatch):
        stubs.submit(state, answers)


@pytest.mark.parametrize(("answer_type", "value", "choices", "expected"), [
    ("yes_no", False, None, "No"), ("yes_no", "false", None, None),
    ("scale", 0, None, "0"), ("scale", 11, None, None), ("scale", True, None, None),
    ("date", "2026-01-02", None, "2026-01-02"), ("date", "2026-02-30", None, None),
    ("choice", "A", ["A", "B"], "A"), ("choice", "a", ["A", "B"], None),
    ("free_text", " Literal answer ", None, " Literal answer "), ("free_text", " ", None, None),
])
def test_structured_answers(monkeypatch, stubs, answer_type, value, choices, expected):
    active = flow.InteractiveIntake(
        selection=["selected"], state="QUESTIONING", transcript=[], safety=SafetyResult(),
        batches=[[question(NAME, answer_type=answer_type, choices=choices)]],
    )

    def screen(messages, **kwargs):
        assert messages[0].text == expected
        raise CompletionError("Stop after validation and safety")

    if expected is not None:
        monkeypatch.setattr(flow, "run_safety", screen)
    batch = flow.AnswerBatch(round=1, answers=[{"question_id": "model-id", "value": value}])
    with pytest.raises(CompletionError if expected is not None else flow.InvalidAnswer):
        stubs.submit(active, batch)
    assert not active.answers and not active.messages


@pytest.mark.parametrize(("widget", "value", "status", "valid"), [
    ("yes_no", "Sometimes, after a long shift.", "answered", True),
    ("choice", " It depends on the week. ", "answered", True),
    ("yes_no", " ", "answered", False),
    ("yes_no", True, "answered", False),
    ("scale", "About five", "answered", False),
    ("date", "Last winter", "answered", False),
    ("yes_no", None, "prefer_not_to_say", False),
])
def test_explicit_own_words(widget, value, status, valid):
    q = question(NAME, answer_type=widget, choices=["A", "B"] if widget == "choice" else None)
    if valid:
        answer = flow.Answer(question_id=q.id, message_id="m", own_words=True, value=value)
        assert flow.Orchestrator.answer_text(q, answer) == value
    else:
        with pytest.raises(ValueError):
            answer = flow.Answer(question_id=q.id, message_id="m", own_words=True, status=status, value=value)
            flow.Orchestrator.answer_text(q, answer)


def test_incomplete_duplicate_and_stale_batches_are_rejected_before_safety(stubs):
    active = flow.InteractiveIntake(
        selection=["selected"], state="QUESTIONING", transcript=[], safety=SafetyResult(),
        batches=[[question(NAME), question("other").model_copy(update={"id": "other"})]],
    )
    answer = {"question_id": "model-id", "value": "Some answer"}
    for batch in ([answer], [answer, answer], [answer, {"question_id": "wrong", "value": "Answer"}]):
        with pytest.raises(flow.InvalidAnswer):
            stubs.submit(active, flow.AnswerBatch(round=1, answers=batch))
    with pytest.raises(flow.StaleBatch):
        stubs.submit(active, flow.AnswerBatch(round=2, answers=[answer]))


@pytest.mark.parametrize("status", flow.ANSWER_OPTIONS)
def test_opt_out_is_ingested_before_extraction(monkeypatch, stubs, status):
    active = flow.InteractiveIntake(
        selection=["selected"], state="QUESTIONING", transcript=[], safety=SafetyResult(),
        batches=[[question(NAME, answer_type="yes_no")]],
    )

    def screen(messages, **kwargs):
        assert messages[0].text == flow.ANSWER_OPTIONS[status]
        return SafetyResult()

    def extract(input, **kwargs):
        assert input.messages[0].text == flow.ANSWER_OPTIONS[status]
        return ExtractionResult(facts=[], raw_records=[])

    def check(input, **kwargs):
        assert input.answers[0].status == status
        assert input.answers[0].value is None
        assert input.answers[0].message_id == input.messages[0].id
        return [Gap(field_id=NAME, reason="missing", current_evidence=[], terminal_answer_status=status)]

    monkeypatch.setattr(flow, "run_safety", screen)
    monkeypatch.setattr(flow, "run_extraction", extract)
    monkeypatch.setattr(flow, "run_reconciliation", lambda *args, **kwargs: ReconciliationResult(facts=[]))
    monkeypatch.setattr(flow, "run_completeness", check)
    result = stubs.submit(active, flow.AnswerBatch(round=1, answers=[{"question_id": "model-id", "status": status}]))
    assert result.state == "RENDERED"
    assert result.result.summary.open_gaps[0].terminal_answer_status == status


@pytest.mark.parametrize(("name", "category", "replay", "expected_topic"), [
    ("Recurring itchy RASH on both arms", "symptom", False, "rash"),
    ("Painful acne along the jaw", "condition", False, "acne"),
    ("Crash injury", "symptom", False, None),
    ("Recurring itchy rash on both arms", "symptom", True, None),
])
def test_only_public_topics_get_a_fresh_live_round_budget(
    monkeypatch, stubs, tmp_path, name, category, replay, expected_topic,
):
    original = processed()
    source = original.messages[0]
    original.reconciliation.facts = [ClinicalFact(
        id="f1", category=category, name=name, attributes={}, negated=False,
        subject="self", asserted_by="patient", certainty="confirmed", reported_at=source.timestamp,
        evidence=[FactEvidence(message_id=source.id, chat_id=source.chat_id, quote=source.text)],
    )]
    gaps = [Gap(field_id=NAME, reason="missing", current_evidence=[])]
    settings = flow.Settings(_env_file=None)
    monkeypatch.setattr(flow, "Settings", lambda: settings)
    monkeypatch.setattr(flow, "run_completeness", lambda input, **kwargs: gaps)
    budgets = []

    def generate(input, **kwargs):
        assert input.research_topic == expected_topic
        assert input.chief_complaint == name
        assert kwargs["settings"] is (settings if expected_topic else None)
        budget = kwargs["budget"]
        if expected_topic:
            assert budget.limit_usd == Decimal("10")
            assert budget.input_usd_per_million == Decimal("8")
            assert budget.output_usd_per_million == Decimal("40")
        else:
            assert budget is None
        budgets.append(budget)
        return QuestionRound(questions=[question(NAME)], raw_count=1)

    monkeypatch.setattr(flow, "run_question_generation", generate)
    orchestrator = flow.Orchestrator(replay=tmp_path if replay else None)
    assert orchestrator.start(["selected"], original).state == "QUESTIONING"
    assert orchestrator.start(["selected"], original).state == "QUESTIONING"
    if expected_topic:
        assert budgets[0] is not budgets[1]
