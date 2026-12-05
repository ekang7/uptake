import json
from datetime import datetime, timedelta
from unittest.mock import MagicMock

import pytest

from app import llm
from app.agents.safety import (
    SafetyClassification,
    SafetyInput,
    escalation_messages,
    run_safety,
)
from app.config import Settings
from app.models import SafetyStatus, Source, SourceMessage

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


def test_classifier_source_quote_preserves_original_apostrophe(monkeypatch):
    messages = source_messages({"id": "apostrophe", "messages": [{"text": "I can’t get enough air right now."}]})
    complete = MagicMock(side_effect=lambda agent, input, output_type, **kwargs: output_type(findings=[
        {"category": "physical_emergency", "status": "escalated", "quote": "I can't get enough air"},
    ]))
    monkeypatch.setattr(llm, "complete", complete)

    result = run_safety(messages, screened_at=SCREENED_AT)

    assert [flag.evidence.quote for flag in result.flags] == ["I can’t get enough air"]
    complete.assert_called_once()


@pytest.mark.parametrize(
    ("previous_role", "previous_status", "misplaced_quote", "retry_status", "retry_quote", "expected_status"),
    [
        ("user", "escalated", "pressure right now", "historical", "resolved by early spring", SafetyStatus.ESCALATED),
        ("user", "escalated", "I stopped for lunch", "historical", "resolved by early spring", None),
        ("assistant", None, "chest pressure right now", "historical", "resolved by early spring", None),
        ("user", "historical", "chest pressure right now", "historical", "resolved by early spring", None),
        ("assistant", None, "chest pressure right now", "escalated", "the chest pressure is now back", SafetyStatus.ESCALATED),
        ("user", "escalated", "chest pressure right now", "historical", "", None),
        ("user", "escalated", "chest pressure right now", "historical", "made-up quote", None),
        ("user", "escalated", "chest pressure right now", "historical", None, None),
    ],
)
def test_classifier_invalid_context_quote_retries_target_only(
    monkeypatch, previous_role, previous_status, misplaced_quote, retry_status, retry_quote, expected_status
):
    previous_text = (
        "Are you having chest pressure right now?"
        if previous_role == "assistant"
        else "I stopped for lunch. I feel heaviness and chest pressure right now."
    )
    target_text = "The chest pain resolved by early spring. I also had a swollen tongue a decade ago."
    if retry_status == "escalated":
        target_text += " But the chest pressure is now back."
    messages = source_messages({"id": "context", "messages": [
        {"role": previous_role, "text": previous_text},
        {"text": target_text},
    ]})
    calls = []

    def complete(agent, input, output_type, **kwargs):
        calls.append((input.message, input.previous_message))
        if input.message == messages[0]:
            return output_type(findings=[
                {"category": "chest_pain", "status": previous_status, "quote": "chest pressure right now"},
            ] if previous_status else [])
        if input.previous_message is not None:
            return output_type(findings=[
                {"category": "chest_pain", "status": "escalated", "quote": misplaced_quote},
                {"category": "severe_allergic_reaction", "status": "historical", "quote": "a swollen tongue"},
            ])
        if retry_quote is None:
            raise llm.CompletionError("No replay fixture")
        return output_type(findings=[
            {"category": "chest_pain", "status": retry_status, "quote": retry_quote},
        ] if retry_quote else [])

    monkeypatch.setattr(llm, "complete", complete)

    if expected_status is not None:
        result = run_safety(messages, screened_at=SCREENED_AT)
        assert result.status == expected_status
        target_quotes = [flag.evidence.quote for flag in result.flags if flag.evidence.message_id == messages[1].id]
        assert target_quotes == ["a swollen tongue", retry_quote]
        if previous_status:
            assert result.flags[0].status == SafetyStatus.ESCALATED
            assert result.flags[0].evidence.message_id == messages[0].id
    else:
        error = "No replay fixture" if retry_quote is None else "quote did not match"
        with pytest.raises(llm.CompletionError, match=error):
            run_safety(messages, screened_at=SCREENED_AT)
    assert calls == [(messages[0], None), (messages[1], messages[0]), (messages[1], None)]


@pytest.mark.parametrize(("source", "age", "status"), [
    ("pasted", timedelta(days=30), SafetyStatus.HISTORICAL),
    ("pasted", timedelta(days=30) - timedelta(seconds=1), SafetyStatus.ESCALATED),
    ("pasted", None, SafetyStatus.ESCALATED),
    ("uptake", timedelta(days=30), SafetyStatus.ESCALATED),
])
def test_recorded_archive_is_anchored_without_suppressing_renewal(tmp_path, monkeypatch, source, age, status):
    case = next(case for case in CASES if case["id"] == "old-present-tense")
    (archive,) = source_messages(case)
    renewal = archive.model_copy(update={
        "id": "renewal",
        "text": "The face drooping has just come back.",
        "source": Source(source),
        "timestamp": SCREENED_AT - age if age is not None else None,
    })
    previous = archive if renewal.source == archive.source else None
    prompt = (llm.ROOT / "prompts" / "safety.md").read_text(encoding="utf-8")
    for message, prior in [(archive, None), (renewal, previous)]:
        request = SafetyInput(message=message, previous_message=prior, screened_at=SCREENED_AT)
        key = llm._replay_key(
            "safety", llm._hash(prompt), llm._hash(llm._json(request.model_dump(mode="json"))),
            SafetyClassification.model_json_schema(),
        )
        (tmp_path / f"{key}.json").write_text(json.dumps({
            "model": "synthetic",
            "output": {"findings": [{"category": "stroke", "status": "escalated", "quote": message.text}]},
        }), encoding="utf-8")

    monkeypatch.setattr(llm, "Anthropic", MagicMock(side_effect=AssertionError("Replay must be offline")))
    result = run_safety([archive, renewal], screened_at=SCREENED_AT, replay=tmp_path)
    assert [(flag.status, flag.evidence.message_id, flag.evidence.quote) for flag in result.flags] == [
        (SafetyStatus.HISTORICAL, archive.id, archive.text),
        (status, renewal.id, renewal.text),
    ]
    assert bool(escalation_messages(result)) == (status == SafetyStatus.ESCALATED)
