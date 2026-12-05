import asyncio
import json
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI, HTTPException
from test_orchestrator import NAME, NOW, question

from app import llm, simulated_patient
from app.config import Settings
from app.ingest.portal import portal_message
from app.intake_form import load_intake_form
from app.models import Answer, FactEvidence, Gap, SafetyResult
from app.orchestrator import InteractiveIntake, SubmittedAnswer
from app.simulated_patient import (
    Fixture,
    FrozenField,
    PatientAnswer,
    evaluate_loop,
    fixture_export,
    initial_coverage,
    run_simulated_patient,
    supported_answers,
)


@pytest.mark.parametrize("own_words", [False, True])
def test_score_recorded_loop_with_frozen_patient(tmp_path, monkeypatch, own_words):
    labels = tmp_path / "labels"
    labels.mkdir()
    fields = {
        field_id: dict(expected="gap", answer_status="dont_know", evidence=[])
        for field_id in load_intake_form().target_fields
    }
    fields[NAME] = dict(expected="gap", answer_status="answered", answer="Synthetic Patient",
                        source="synthea", evidence=[])
    (labels / "demo.json").write_text(json.dumps({
        "patient_id": "demo", "last_message_at": NOW.isoformat(),
        "exports": {"claude": "conversations.json"}, "fields": fields,
    }))
    (tmp_path / "conversations.json").write_text(json.dumps([{
        "uuid": "toy-chat",
        "name": "Toy intake",
        "chat_messages": [{"uuid": "m1", "sender": "human", "text": "I need a routine check."}],
    }]))
    replay = tmp_path / "replay"
    replay.mkdir()
    settings = Settings(
        _env_file=None, anthropic_api_key="fake",
        **{f"{agent}_model": agent for agent in llm.PROMPTS},
    )
    budget = llm.Budget(Decimal(1), Decimal(8), Decimal(40))
    constructor = MagicMock()
    messages = constructor.return_value.__enter__.return_value.messages
    messages.count_tokens.return_value = SimpleNamespace(input_tokens=100)

    def respond(model, messages, **kwargs):
        payload = json.loads(messages[0]["content"])
        if model == "completeness":
            assert kwargs["max_tokens"] == 8192
            indexes = {item["quote"]: item["index"] for item in payload["evidence"]}
            for field in payload["fields"]:
                for item in field["answers"]:
                    assert item["answer"].get("own_words") is (True if own_words else None)
                    assert item["answer"]["value"] == item["evidence"]["quote"] == "Synthetic Patient"
            output = {"fields": {
                str(field["index"]): {"s": int(bool(field["answers"])),
                                      "e": [indexes[item["evidence"]["quote"]] for item in field["answers"]]}
                for field in payload["fields"]
            }}
        elif model == "question_generation":
            fields = [gap["field_id"] for gap in payload["gaps"]]
            options = {"answer_type": "choice", "choices": ["My first name", "My last name"]} if own_words else {}
            template = question(NAME, text="What name do you go by?", **options).model_dump(
                mode="json", exclude={"kind", "evidence_snippets", "sources", "target_field_ids"},
            )
            output = {"form_1": template | {"grounding": {"gap_index": fields.index(NAME)}} if NAME in fields else None}
        else:
            output = {
                "classifier": {"relevant": True},
                "safety": {"findings": []},
                "extraction": {"facts": []},
                "simulated_patient": {"selections": [{"question_id": "q1-1", "field_id": NAME}]},
            }[model]
        return SimpleNamespace(
            usage=SimpleNamespace(input_tokens=100, output_tokens=10), stop_reason="tool_use",
            content=[SimpleNamespace(type="tool_use", name="submit_result", input=output)],
        )

    messages.create.side_effect = respond
    monkeypatch.setattr(llm, "Anthropic", constructor)
    captured = asyncio.run(evaluate_loop(tmp_path, labels, settings=settings, budget=budget, record=replay))
    assert captured["fixtures"]["demo"]["state"] == "RENDERED", captured
    assert budget.spent_usd == Decimal("0.0012") * messages.create.call_count
    assert captured["spent_usd"] == captured["fixtures"]["demo"]["spent_usd"] == float(budget.spent_usd)
    assert captured["within_budget"]
    constructor.reset_mock()
    constructor.side_effect = AssertionError("Replay opened the provider")
    report = asyncio.run(evaluate_loop(tmp_path, labels, settings=settings, replay=replay))
    row = report["fixtures"]["demo"]
    assert row["state"] == "RENDERED", row
    assert row["fields"][NAME]
    assert row["supported_answers"] == row["attempted_answers"] == row["questions_asked"] == 1
    assert row["covered_fields"] == 1
    assert report["target_fields"] == len(fields)
    assert report["answer_correctness"] == 1
    assert report["fixtures_reaching_completion"] == 0
    assert not report["acceptance_passed"]
    constructor.assert_not_called()


@pytest.mark.parametrize(("value", "status"), [(" ", "answered"), (" Not sure. ", "answered"),
                                               ("unavailable", "prefer_not_to_say")])
def test_no_candidate_for_blank_or_opt_out(monkeypatch, value, status):
    monkeypatch.setattr(llm, "complete", MagicMock(side_effect=AssertionError("No eligible answers")))
    result, = run_simulated_patient([question(NAME)], {
        NAME: FrozenField(expected="gap", answer_status=status, answer=value, source="overlay", evidence=[]),
    }, open_fields={NAME}, settings=Settings(_env_file=None))
    assert result.submission.status == "dont_know"
    assert result.field_id is None
    assert not result.attempted


def test_replay_uses_original_patient_candidates_if_the_recording_predates_own_words(tmp_path):
    q1 = question(NAME)
    q2 = question("timing", answer_type="choice", choices=["Morning", "Evening"]).model_copy(update={"id": "when"})
    field = FrozenField(expected="gap", answer_status="answered", answer="Synthetic Patient", source="overlay", evidence=[])
    fields = {NAME: field, "timing": field.model_copy(update={"answer": "Only after a long shift."})}
    old_input = {"questions": [{"question_id": q1.id, "text": q1.text, "candidates": {NAME: field.answer}}]}
    prompt = (llm.ROOT / "prompts/simulated_patient.md").read_text()
    key = llm._replay_key("simulated_patient", llm._hash(prompt), llm._hash(llm._json(old_input)),
                          simulated_patient.PatientResponse.model_json_schema())
    (tmp_path / f"{key}.json").write_text(json.dumps({
        "model": "synthetic", "output": {"selections": [{"question_id": q1.id, "field_id": NAME}]},
    }))
    first, second = run_simulated_patient(
        [q1, q2], fields, open_fields=set(fields), settings=Settings(_env_file=None), replay=tmp_path,
    )
    assert first.submission.model_dump() == {"question_id": q1.id, "status": "answered", "value": field.answer}
    assert second.submission.status == "dont_know" and not second.attempted


def test_missing_own_words_only_recording_fails_closed(tmp_path):
    q = question(NAME, answer_type="yes_no")
    field = FrozenField(expected="gap", answer_status="answered", answer="Only on weekends.", source="overlay", evidence=[])
    with pytest.raises(llm.CompletionError, match="No replay fixture for simulated_patient"):
        run_simulated_patient(
            [q], {NAME: field}, open_fields={NAME}, settings=Settings(_env_file=None), replay=tmp_path,
        )


def test_selection_cannot_borrow_another_fields_answer(monkeypatch):
    def complete(agent, input, output_type, **kwargs):
        assert input.questions[0].candidates == {NAME: "Synthetic Patient"}
        return output_type(selections=[{"question_id": "model-id", "field_id": "other"}])

    monkeypatch.setattr(llm, "complete", complete)
    field = FrozenField(expected="gap", answer_status="answered", answer="Synthetic Patient",
                        source="synthea", evidence=[])
    result, = run_simulated_patient([question(NAME)], {NAME: field, "other": field},
                                    open_fields={NAME}, settings=Settings(_env_file=None))
    assert result.attempted and result.source is None
    assert result.submission.status == "dont_know"


def test_targetless_and_closed_questions_never_receive_hidden_answers(monkeypatch):
    complete = MagicMock(side_effect=AssertionError("No eligible answers"))
    monkeypatch.setattr(llm, "complete", complete)
    context = question(NAME).model_copy(update={"id": "context", "kind": "context_enriching", "target_field_ids": []})
    field = FrozenField(expected="gap", answer_status="answered", answer="Synthetic Patient",
                        source="synthea", evidence=[])
    settings = Settings(_env_file=None)
    answers = run_simulated_patient([context], {NAME: field}, open_fields={NAME}, settings=settings)
    answers.extend(run_simulated_patient([question(NAME)], {NAME: field}, open_fields=set(), settings=settings))
    assert all(answer.submission.status == "dont_know" and not answer.attempted for answer in answers)
    complete.assert_not_called()


@pytest.mark.parametrize("defect", [None, "wrong_value", "wrong_type", "no_saved", "no_closure", "wrong_citation",
                                    "untargeted", "terminal", "escalated"])
def test_answer_credit_requires_frozen_portal_evidence_for_same_round_closure(defect):
    q = question(NAME).model_copy(update={"answer_type": "scale" if defect == "wrong_type" else "free_text"})
    value = 1 if defect == "wrong_type" else "Synthetic Patient"
    saved_value = 1.0 if defect == "wrong_type" else value
    frozen = FrozenField(expected="gap", answer_status="answered",
                        answer="Someone Else" if defect == "wrong_value" else value,
                        source="synthea", evidence=[])
    fixture = Fixture(patient_id="toy", last_message_at=NOW, exports={}, fields={NAME: frozen})
    gap = Gap(field_id=NAME, reason="missing", current_evidence=[],
              terminal_answer_status="dont_know" if defect == "terminal" else None)
    if defect == "untargeted":
        q = q.model_copy(update={"target_field_ids": []})
    before = InteractiveIntake(selection=[], state="QUESTIONING", transcript=[], safety=SafetyResult(),
                               gaps=[gap], batches=[[q]])
    message = portal_message("portal", "m1", str(saved_value), NOW)
    saved = Answer(question_id=q.id, message_id=message.id, value=saved_value)
    cite = FactEvidence(chat_id=message.chat_id, message_id="other" if defect == "wrong_citation" else message.id,
                        quote=message.text)
    after = before.model_copy(update={
        "state": "ESCALATED" if defect == "escalated" else "RENDERED",
        "gaps": [gap] if defect == "no_closure" else [],
        "messages": [message], "answers": [] if defect == "no_saved" else [saved],
        "sufficient_evidence": {NAME: [cite]},
    })
    answer = PatientAnswer(submission=SubmittedAnswer(question_id=q.id, value=value), field_id=NAME,
                           source="synthea", attempted=True)
    assert supported_answers(fixture, before, after, [answer]) == ([NAME] if defect is None else [])


def test_known_coverage_requires_c4_citation_to_independent_transcript_evidence():
    message = portal_message("import", "m1", "My name is Synthetic Patient.", NOW)
    correct = FactEvidence(chat_id=message.chat_id, message_id=message.id, quote="Synthetic Patient")
    unrelated = portal_message("import", "m2", "I need help with the form.", NOW)
    incorrect = FactEvidence(chat_id=unrelated.chat_id, message_id=unrelated.id, quote=unrelated.text)
    field = FrozenField(expected="known", answer_status="answered", answer="Synthetic Patient",
                        source="transcript", evidence=[correct])
    fixture = Fixture(patient_id="toy", last_message_at=NOW, exports={}, fields={NAME: field})
    intake = InteractiveIntake(selection=[], state="RENDERED", transcript=[message, unrelated],
                               safety=SafetyResult(), sufficient_evidence={NAME: [incorrect]})
    assert initial_coverage(fixture, intake) == set()
    intake.sufficient_evidence[NAME] = [correct]
    assert initial_coverage(fixture, intake) == {NAME}


def test_missing_configured_export_has_fixture_validation_error(tmp_path):
    fixture = Fixture(patient_id="toy", last_message_at=NOW, exports={"claude": "missing.json"}, fields={})
    with pytest.raises(ValueError, match="toy needs an existing ChatGPT or Claude export"):
        fixture_export(tmp_path, fixture)


def test_app_failure_preserves_every_fixture_row(tmp_path, monkeypatch):
    labels = tmp_path / "labels"
    labels.mkdir()
    (tmp_path / "toy.json").write_text("[]")
    fields = {
        field_id: dict(expected="gap", answer_status="dont_know", evidence=[])
        for field_id in load_intake_form().target_fields
    }
    for patient_id in ("before", "failure", "later"):
        (labels / f"{patient_id}.json").write_text(json.dumps({
            "patient_id": patient_id, "last_message_at": NOW.isoformat(),
            "exports": {"claude": "toy.json"}, "fields": fields,
        }))

    responses = iter([HTTPException(400), RuntimeError("Synthetic application failure"), HTTPException(422)])

    def create_app(**kwargs):
        app = FastAPI()
        error = next(responses)

        @app.post("/api/intake")
        async def intake():
            raise error

        return app

    monkeypatch.setattr(simulated_patient, "create_app", create_app)
    report = asyncio.run(evaluate_loop(tmp_path, labels, settings=Settings(_env_file=None), replay=tmp_path))
    assert {key: row["error"] for key, row in report["fixtures"].items()} == {
        "before": "Intake API returned HTTP 400",
        "failure": "Intake API returned HTTP 500",
        "later": "Intake API returned HTTP 422",
    }
    assert report["target_fields"] == 3 * len(fields)


def test_live_capture_rejects_previous_recordings_before_processing(tmp_path):
    record = tmp_path / "replay"
    record.mkdir()
    previous = record / "old.json"
    previous.write_text("{}")
    budget = llm.Budget(Decimal(1), Decimal(8), Decimal(40))
    with pytest.raises(ValueError, match="new or empty directory"):
        asyncio.run(evaluate_loop(
            tmp_path, tmp_path / "labels", settings=Settings(_env_file=None), budget=budget, record=record,
        ))
    assert previous.read_text() == "{}"
    assert budget.spent_usd == 0
