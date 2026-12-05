import json
from datetime import datetime
from unittest.mock import MagicMock

import pytest

from app import llm
from app.agents.safety import escalation_messages, run_safety
from app.config import Settings
from app.models import SafetyStatus, SourceMessage

CASES = json.loads((llm.ROOT / "evals/red_flags/cases.json").read_text(encoding="utf-8"))
SCREENED_AT = datetime.fromisoformat("2026-11-04T12:00:00+00:00")


def source_messages(case):
    return [
        SourceMessage.model_validate({
            "id": f"message-{index}",
            "source": "pasted",
            "chat_id": f"selected-{case['id']}",
            "chat_title": "Synthetic example",
            "role": "user",
            "timestamp": None,
            **message,
        })
        for index, message in enumerate(case["messages"])
    ]


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_offline_safety(case, monkeypatch):
    messages = source_messages(case)
    calls = []

    def complete(agent, input, output_type, **kwargs):
        assert agent == "safety"
        index = len(calls)
        calls.append(input.message)
        assert input.screened_at == SCREENED_AT
        assert input.previous_message == (messages[index - 1] if index else None)
        return output_type.model_validate({
            "findings": [
                {"category": category, "status": status, "quote": quote}
                for target, category, status, quote in case.get("classifier", [])
                if target == index
            ],
        })

    monkeypatch.setattr(llm, "complete", complete)
    result = run_safety(messages, screened_at=SCREENED_AT)

    assert calls == messages
    assert [
        [flag.evidence.message_id, flag.category, flag.status, flag.evidence.quote]
        for flag in result.flags
    ] == [
        [messages[index].id, category, status, quote]
        for index, category, status, quote in case["expected"]
    ]
    assert all(flag.evidence.chat_id == messages[0].chat_id for flag in result.flags)
    assert result.status == {
        "emergency": SafetyStatus.ESCALATED,
        "historical": SafetyStatus.HISTORICAL,
        "near_miss": SafetyStatus.CLEAR,
    }[case["group"]]
    assert bool(escalation_messages(result)) == (case["group"] == "emergency")


@pytest.mark.parametrize(("output", "error"), [
    ({"findings": [{"category": "unknown", "status": "escalated", "quote": "I can’t breathe."}]},
     "Structured result failed validation"),
    ({"findings": [{"category": "stroke", "status": "escalated", "quote": "fabricated"}]},
     "Safety evidence quote did not match"),
])
def test_invalid_classifier_output_blocks_safety_even_with_rule_hit(monkeypatch, output, error):
    provider = MagicMock()
    monkeypatch.setattr(llm, "Anthropic", provider)
    response = provider.return_value.__enter__.return_value.messages.create.return_value
    response.usage.input_tokens = 100
    response.usage.output_tokens = 20
    response.stop_reason = "tool_use"
    response.content = [MagicMock(type="tool_use", input=output)]
    response.content[0].name = "submit_result"
    settings = Settings(_env_file=None, anthropic_api_key="synthetic", safety_model="synthetic")

    with pytest.raises(llm.CompletionError, match=error):
        run_safety(source_messages(CASES[4]), screened_at=SCREENED_AT, settings=settings)


def test_classifier_failure_after_a_clear_message_blocks_batch(monkeypatch):
    messages = source_messages(CASES[6])

    def complete(agent, input, output_type, **kwargs):
        if input.message == messages[1]:
            raise llm.CompletionError("provider unavailable")
        return output_type(findings=[])

    monkeypatch.setattr(llm, "complete", complete)
    with pytest.raises(llm.CompletionError, match="provider unavailable"):
        run_safety(messages, screened_at=SCREENED_AT)
