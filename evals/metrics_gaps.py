"""Gap precision/recall per reason vs labels.json expected_gaps, and open gaps vs the question budget.

Facts come from the labels, so the score does not depend on the extractor. Contradictions are the
reconciler's output; here they are built from the labels, so the contradictory score checks only
that they are passed through, not that they are detected.
"""
import json
from collections import Counter
from pathlib import Path

from app.agents.completeness import PROFILE_FIELDS, run_completeness
from app.models import ClinicalFact, CompletenessIn, Contradiction, Evidence, GroundTruth

QUESTION_BUDGET = 20  # SPEC §3[F]


def labelled_input(patient: Path) -> tuple[CompletenessIn, set[tuple[str, str]]]:
    """The checker's input built from a patient's labels, and the expected (field_id, reason) pairs."""
    truth = GroundTruth.model_validate(json.loads((patient / "labels.json").read_text()))
    facts = [
        ClinicalFact(
            id=f"f{i}",
            **f.model_dump(include={"category", "name", "subject", "asserted_by", "negated", "field_ids"}),
            certainty="suspected" if f.asserted_by == "ai_suggestion" else "confirmed",
            evidence=[Evidence(chat_id=f.chat_id, message_id=f.message_id, quote=f.quote)],
        )
        for i, f in enumerate(truth.facts)
    ]
    contradictions = [
        Contradiction(
            fact_ids=[f.id for f in facts if g.field_id in f.field_ids],
            field_ids=[g.field_id],
            description="labelled contradiction",
        )
        for g in truth.expected_gaps
        if g.reason == "contradictory"
    ]
    expected = {(g.field_id, g.reason) for g in truth.expected_gaps if g.field_id not in PROFILE_FIELDS}
    return CompletenessIn(facts=facts, contradictions=contradictions), expected


def gap_metrics(patients: list[Path]) -> dict:
    hit, found, wanted = Counter(), Counter(), Counter()
    scores = {}
    for patient in patients:
        checker_input, expected = labelled_input(patient)
        got = {(g.field_id, g.reason) for g in run_completeness(checker_input).gaps}
        for counter, pairs in ((hit, got & expected), (found, got), (wanted, expected)):
            for _, reason in pairs:
                counter[reason] += 1
                counter["all"] += 1
        for kind, pairs in (("false_positive", got - expected), ("false_negative", expected - got)):
            for field_id, reason in sorted(pairs):
                print(f"{patient.name} {kind} {reason} {field_id}")
        scores[f"gaps_open_{patient.name}"] = len(got)
        scores[f"gaps_over_budget_{patient.name}"] = max(0, len(got) - QUESTION_BUDGET)
    for reason in ("all", "missing", "vague", "contradictory"):
        # None: nothing to score, which is not the same as a perfect score.
        scores[f"gap_precision_{reason}"] = hit[reason] / found[reason] if found[reason] else None
        scores[f"gap_recall_{reason}"] = hit[reason] / wanted[reason] if wanted[reason] else None
    return scores
