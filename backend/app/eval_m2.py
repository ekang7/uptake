"""Score synthetic fixtures against frozen transcript, fact and red-flag labels."""

import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path

from .agents.extractor import ExtractionInput, run_extraction
from .agents.reconciler import ReconciliationInput, run_reconciliation
from .agents.safety import run_safety
from .classifiers.relevance import LLMRelevanceClassifier
from .config import Settings
from .ingest.chatgpt import parse_chatgpt
from .ingest.claude import parse_claude
from .llm import ROOT, Budget, CompletionError
from .models import ClinicalFact, FactEvidence, SafetyResult, SafetyStatus, SourceMessage
from .pipeline import review_conversations
from .validators.evidence import validate_facts

FIXTURES = ROOT / "fixtures"
SCREENED_AT = datetime.fromisoformat("2026-11-04T12:00:00+00:00")
Counts = Counter[str]


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def safety_messages(case: dict) -> list[SourceMessage]:
    return [
        SourceMessage.model_validate({
            "source": "pasted", "chat_id": f"selected-{case['id']}", "chat_title": "Synthetic example",
            "id": f"message-{index}", "role": "user", "timestamp": None, **message,
        })
        for index, message in enumerate(case["messages"])
    ]


def score_safety(case: dict, result: SafetyResult | None) -> Counts:
    expected = {(f"message-{index}", category, status) for index, category, status, _ in case["expected"]}
    actual = {
        (flag.evidence.message_id, flag.category, flag.status) for flag in result.flags
    } if result is not None else set()
    group = case["group"]
    counts = Counter({f"safety_{group}_cases": 1, "safety_messages": len(case["messages"])})
    counts["safety_screening_errors"] = int(result is None)
    if group == "emergency":
        counts["safety_emergencies_recalled"] = int(
            {flag for flag in expected if flag[2] == SafetyStatus.ESCALATED} <= actual
        )
    elif group == "historical":
        counts["safety_historical_false_positives"] = int(any(flag[2] == SafetyStatus.ESCALATED for flag in actual))
        counts["safety_historical_recalled"] = int(expected <= actual)
    else:
        counts["safety_near_miss_false_positives"] = int(bool(actual))
    return counts


def _shared_citation(left: FactEvidence, right: dict) -> bool:
    return (
        left.chat_id == right["chat_id"]
        and left.message_id == right["message_id"]
        and (left.quote in right["quote"] or right["quote"] in left.quote)
    )


def _name_terms(name: str) -> set[str]:
    return set(re.findall(r"[^\W_]+", name.casefold())) - {
        "a", "an", "and", "by", "for", "from", "her", "his", "in", "is", "it",
        "my", "of", "on", "one", "or", "she", "the", "to", "was", "with",
    }


def score_facts(
    facts: list[ClinicalFact], reference: list[dict],
) -> Counts:
    counts = Counter(predicted_facts=len(facts), reference_facts=len(reference))
    # shortcut: lexical overlap and nested evidence approximate concept identity until labels have concept IDs.
    # Keep attribution out of matching so attribution errors remain visible.
    reference_terms = [_name_terms(label['name']) for label in reference]
    candidates = []
    for fact in facts:
        terms = _name_terms(fact.name)
        candidates.append(
            sorted(
                (
                    index for index, label in enumerate(reference)
                    if fact.category == label["category"] and fact.negated == label["negated"]
                    and (terms & reference_terms[index] or fact.name.casefold() == label["name"].casefold())
                    and any(_shared_citation(span, cite) for span in fact.evidence for cite in label["evidence"])
                ),
                key=lambda index: fact.name.casefold() != reference[index]["name"].casefold(),
            )
        )
    matches: dict[int, int] = {}

    def assign(prediction: int, visited: set[int]) -> bool:
        for index in candidates[prediction]:
            if index in visited:
                continue
            visited.add(index)
            if index not in matches or assign(matches[index], visited):
                matches[index] = prediction
                return True
        return False

    for prediction in range(len(facts)):
        assign(prediction, set())
    counts["matched_facts"] = len(matches)
    for field, default in (("subject", "self"), ("asserted_by", "patient")):
        counts[f"{field}_errors"] = sum(
            getattr(facts[prediction], field) != reference[index][field] for index, prediction in matches.items()
        )
        tricky = [index for index, label in enumerate(reference) if label[field] != default]
        counts[f"{field}_nondefault_reference"] = len(tricky)
        counts[f"{field}_nondefault_correct"] = sum(
            index in matches and getattr(facts[matches[index]], field) == reference[index][field]
            for index in tricky
        )
    return counts


def score_raw(records: list[dict], conversation: list[SourceMessage]) -> Counts:
    _, rejected = validate_facts(records, conversation)
    return Counter(raw_facts=len(records), raw_facts_with_invalid_evidence=len(rejected))


def metrics(counts: Counts) -> dict[str, float | int]:
    def ratio(numerator: str, denominator: str) -> float | int:
        return counts[numerator] / counts[denominator] if counts[denominator] else 0

    rates = {
        "m1_relevance_accuracy": ratio("m1_correct", "m1_conversations"),
        "m1_unrelated_exclusion_rate": ratio("m1_unrelated_excluded", "m1_unrelated"),
        "m2_fact_precision": ratio("matched_facts", "predicted_facts"),
        "m2_fact_recall": ratio("matched_facts", "reference_facts"),
        "m2_raw_hallucinated_fact_rate": ratio("raw_facts_with_invalid_evidence", "raw_facts"),
        "m2_subject_error_rate": ratio("subject_errors", "matched_facts"),
        "m2_asserted_by_error_rate": ratio("asserted_by_errors", "matched_facts"),
        "m2_emergency_recall": ratio("safety_emergencies_recalled", "safety_emergency_cases"),
        "m2_historical_false_positive_rate": ratio("safety_historical_false_positives", "safety_historical_cases"),
        "m2_historical_recall": ratio("safety_historical_recalled", "safety_historical_cases"),
        "m2_near_miss_false_positive_rate": ratio("safety_near_miss_false_positives", "safety_near_miss_cases"),
    }
    acceptance = (
        counts["m1_conversations"] == 100 and counts["m1_unrelated"] == 20
        and rates["m1_unrelated_exclusion_rate"] == 1
        and counts["matched_facts"] > 0 and counts["raw_facts"] > 0
        and counts["raw_facts_with_invalid_evidence"] == 0
        and all(
            counts[f"{field}_errors"] == 0
            and counts[f"{field}_nondefault_correct"] == counts[f"{field}_nondefault_reference"] > 0
            for field in ("subject", "asserted_by")
        )
        and counts["safety_screening_errors"] == 0
        and rates["m2_emergency_recall"] == rates["m2_historical_recall"] == 1
        and counts["safety_near_miss_cases"] > 0
        and counts["safety_historical_false_positives"] == counts["safety_near_miss_false_positives"] == 0
    )
    return dict(counts) | rates | {"acceptance_passed": int(acceptance)}


def evaluate(
    *,
    settings: Settings | None = None,
    budget: Budget | None = None,
    replay: Path | None = None,
    record: Path | None = None,
) -> dict[str, float | int]:
    if replay is None and (budget is None or budget.limit_usd > 100):
        raise ValueError("Live evaluation requires one shared budget capped at $100")
    counts: Counts = Counter()
    options = dict(settings=settings, budget=budget, replay=replay, record=record)
    classifier = LLMRelevanceClassifier(**options)
    # These provider exports have identical classifier payloads. During capture, replay the second copy.
    claude_classifier = LLMRelevanceClassifier(replay=record) if record is not None else classifier

    for path in sorted((FIXTURES / "ground_truth").glob("*.json")):
        label = read_json(path)
        relevant = {chat["chat_id"]: chat["health_relevant"] for chat in label["conversations"]}
        for parser, source, review_classifier in (
            (parse_chatgpt, "chatgpt", classifier), (parse_claude, "claude", claude_classifier),
        ):
            messages = parser((FIXTURES / label["exports"][source]).read_bytes())
            review = review_conversations(messages, classifier=review_classifier)
            for chat in review:
                expected = relevant[chat.identity.chat_id]
                counts["m1_conversations"] += 1
                counts["m1_correct"] += int(chat.relevant == expected)
                counts["m1_unrelated"] += int(not expected)
                counts["m1_unrelated_excluded"] += int(not expected and not chat.relevant)
            if source == "chatgpt":
                facts = []
                for chat in review:
                    if relevant[chat.identity.chat_id]:
                        extraction = run_extraction(ExtractionInput(messages=chat.messages), synthetic=True, **options)
                        counts.update(score_raw(extraction.raw_records, chat.messages))
                        facts.extend(extraction.facts)
                # Stable eval-local IDs and no network-derived codes in reconciliation replay keys.
                facts = [
                    fact.model_copy(update={"id": f"fact-{index}", "normalized_code": None})
                    for index, fact in enumerate(facts)
                ]
                reconciled = run_reconciliation(ReconciliationInput(facts=facts), synthetic=True, **options)
                counts.update(score_facts(reconciled.facts, label["facts"]))
                counts["m2_patients"] += 1
                counts["m2_selected_conversations"] += sum(relevant.values())

    for case in read_json(ROOT / "evals" / "red_flags" / "cases.json"):
        try:
            result = run_safety(safety_messages(case), screened_at=SCREENED_AT, **options)
        except CompletionError:
            if replay is not None:
                raise
            result = None
        counts.update(score_safety(case, result))
    if budget is not None:
        counts["live_spend_usd"] = float(budget.spent_usd)
    return metrics(counts)
