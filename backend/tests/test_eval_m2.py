import json
from collections import Counter
from decimal import Decimal
from unittest.mock import MagicMock, Mock

from app.eval_m2 import metrics, score_facts, score_raw, score_safety
from app.models import ClinicalFact, SafetyResult, SourceMessage
from test_pipeline import candidate, message


def test_fact_rates_count_raw_drops_and_attribution_separately():
    source = message("message")
    expected = candidate(source, subject="family:mother", asserted_by="clinician_reported")
    predicted = ClinicalFact.model_validate(candidate(source, subject="family:mother"))
    extra = predicted.model_copy(update={"name": "headache"})
    invalid = candidate(source, quote="fabricated")
    counts = score_facts([predicted, extra], [expected])
    counts.update(score_raw([candidate(source), invalid], [source]))
    report = metrics(counts)
    assert report["m2_fact_precision"] == 0.5
    assert report["m2_fact_recall"] == 1
    assert report["m2_raw_hallucinated_fact_rate"] == 0.5
    assert report["m2_subject_error_rate"] == 0
    assert report["m2_asserted_by_error_rate"] == 1
    assert report["subject_nondefault_correct"] == 1
    assert report["asserted_by_nondefault_correct"] == 0

    duplicates = score_facts([predicted, predicted], [expected])
    assert duplicates["matched_facts"] == 1


def test_raw_scoring_rejects_quotes_joined_across_a_sentence():
    first = (
        "I've got a really painful lump in my left armpit again. "
        "It's about the size of a grape, red, and it hurts every time I put my arm down."
    )
    recurrence = "This is the fourth or fifth one I've had since last October."
    source = message("p01-lump-1", text=f"{first} I'm 41, female. {recurrence} What is going on?")
    joined = candidate(source, quote=f"{first} {recurrence}")
    separate = candidate(source, quote=first)
    separate["evidence"].extend(candidate(source, quote=recurrence)["evidence"])

    assert score_raw([joined], [source]) == Counter(raw_facts=1, raw_facts_with_invalid_evidence=1)
    assert score_raw([separate], [source]) == Counter(raw_facts=1, raw_facts_with_invalid_evidence=0)


def test_safety_scores_against_frozen_case_labels():
    evidence = {"chat_id": "chat", "message_id": "message-0", "quote": "exact"}
    result = SafetyResult(flags=[{"category": "stroke", "status": "escalated", "evidence": evidence}])
    emergency = {"group": "emergency", "messages": [{}], "expected": [[0, "stroke", "escalated", "exact"]]}
    historical = {"group": "historical", "messages": [{}], "expected": [[0, "stroke", "historical", "exact"]]}
    counts = score_safety(emergency, result) + score_safety(emergency, SafetyResult())
    counts += score_safety(historical, result)
    report = metrics(counts)
    assert report["m2_emergency_recall"] == 0.5
    assert report["m2_historical_false_positive_rate"] == 1
    assert report["m2_historical_recall"] == 0
    assert report["safety_messages"] == 3
    assert not report["acceptance_passed"]


def test_zero_output_cannot_pass():
    counts = Counter(
        m1_conversations=100, m1_unrelated=20, m1_unrelated_excluded=20,
        safety_emergency_cases=9, safety_emergencies_recalled=9,
        safety_historical_cases=2, safety_historical_recalled=2, safety_near_miss_cases=4,
        reference_facts=10,
    )
    report = metrics(counts)
    assert report["m2_fact_recall"] == 0
    assert report["acceptance_passed"] == 0
    counts.update(
        predicted_facts=10, raw_facts=10, matched_facts=10,
        subject_nondefault_reference=1, subject_nondefault_correct=1,
        asserted_by_nondefault_reference=1, asserted_by_nondefault_correct=1,
    )
    assert metrics(counts)["acceptance_passed"] == 1
    counts["raw_facts_with_invalid_evidence"] = 1
    assert metrics(counts)["acceptance_passed"] == 0


def test_recorded_eval_wires_both_exports_and_all_original_cases(monkeypatch, tmp_path):
    from app import llm
    from app.agents.extractor import SpanMessage
    from app.config import Settings
    from app.eval_m2 import evaluate

    def respond(*, model, messages, **kwargs):
        if model == "extraction":
            payload = json.loads(messages[0]["content"])
            source = SpanMessage.model_validate(payload["messages"][0])
            speaker = "patient" if source.role == "user" else "ai_suggestion"
            output = {"facts": [candidate(source, span_id=next(iter(source.spans)), asserted_by=speaker)]}
        else:
            output = {
                "classifier": {"relevant": False},
                "safety": {"findings": []},
                "reconciliation": {"duplicates": [], "contradictions": []},
            }[model]
        block = Mock(type="tool_use", input=output)
        block.name = "submit_result"
        return Mock(stop_reason="tool_use", content=[block], usage=Mock(input_tokens=10, output_tokens=10))

    client = Mock()
    client.messages.create.side_effect = respond
    client.messages.count_tokens.return_value.input_tokens = 100
    provider = MagicMock()
    provider.return_value.__enter__.return_value = client
    monkeypatch.setattr(llm, "Anthropic", provider)
    monkeypatch.setattr(llm, "write_run_metadata", Mock())
    settings = Settings(
        _env_file=None, anthropic_api_key="fake-key", classifier_model="classifier",
        extraction_model="extraction", safety_model="safety", reconciliation_model="reconciliation",
    )
    budget = llm.Budget(Decimal(1), Decimal(1), Decimal(1))
    live = evaluate(settings=settings, budget=budget, record=tmp_path)
    provider.reset_mock()
    report = evaluate(replay=tmp_path)
    provider.assert_not_called()
    assert {key: value for key, value in live.items() if key != "live_spend_usd"} == report
    assert report["m1_conversations"] == 100
    assert report["m1_unrelated"] == report["m1_unrelated_excluded"] == 20
    assert report["m2_patients"] == 10
    assert report["m2_selected_conversations"] == report["raw_facts"] == report["predicted_facts"] == 40
    assert report["safety_emergency_cases"] == 9
    assert report["safety_historical_cases"] == 2
    assert report["safety_near_miss_cases"] == 4
    assert report["m2_emergency_recall"] == 5 / 9
    assert report["acceptance_passed"] == 0
