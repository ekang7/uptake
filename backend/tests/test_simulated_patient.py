import asyncio
import json
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app import llm
from app.config import Settings
from app.intake_form import load_intake_form
from app.simulated_patient import FrozenField, evaluate_loop, run_simulated_patient
from intake_demo import RECORDINGS
from test_orchestrator import NAME, NOW, question


def test_score_recorded_loop_with_frozen_patient(tmp_path, monkeypatch):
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
        "exports": {"chatgpt": "conversations.json"}, "fields": fields,
    }))
    conversations = json.loads((RECORDINGS / "conversations.json").read_bytes())
    (tmp_path / "conversations.json").write_text(json.dumps([
        chat for chat in conversations if chat["uuid"] == "itch"
    ]))
    replay = tmp_path / "replay"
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
            output = {"fields": [
                {"field_id": field["field_id"],
                 "status": "sufficient" if field["answers"] else "missing",
                 "evidence": [item["evidence"] for item in field["answers"]]}
                for field in payload["fields"]
            ]}
        elif model == "question_generation":
            asked = NAME in {gap["field_id"] for gap in payload["gaps"]}
            output = {"questions": [
                question(NAME, text="What name do you go by?").model_dump(mode="json")
            ] if asked else []}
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
    }, settings=Settings(_env_file=None))
    assert result.submission.status == "dont_know"
    assert result.field_id is None
    assert not result.attempted


def test_selection_cannot_borrow_another_fields_answer(monkeypatch):
    def complete(agent, input, output_type, **kwargs):
        assert input.questions[0].candidates == {NAME: "Synthetic Patient"}
        return output_type(selections=[{"question_id": "model-id", "field_id": "other"}])

    monkeypatch.setattr(llm, "complete", complete)
    field = FrozenField(expected="gap", answer_status="answered", answer="Synthetic Patient",
                        source="synthea", evidence=[])
    result, = run_simulated_patient([question(NAME)], {NAME: field, "other": field},
                                    settings=Settings(_env_file=None))
    assert result.attempted and result.source is None
    assert result.submission.status == "dont_know"
