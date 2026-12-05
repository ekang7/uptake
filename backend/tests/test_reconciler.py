from pathlib import Path

import pytest

from app.agents.reconciler import ReconciliationInput, run_reconciliation
from app.models import ClinicalFact

REPLAY = Path(__file__).parent / "recordings" / "reconciliation"
JAN = "2026-01-04T12:00:00Z"
MAR = "2026-03-04T12:00:00Z"


def pain(id, quote, **changes):
    return ClinicalFact.model_validate({
        "id": id, "category": "symptom", "name": "skin pain", "subject": "self",
        "asserted_by": "patient", "negated": False, "certainty": "confirmed",
        "attributes": {"severity_0_10": 4}, "observed_at": JAN, "reported_at": JAN,
        "evidence": [{"chat_id": id, "message_id": id, "quote": quote}],
        **changes,
    })


def accepted_facts():
    return [
        pain("first", "My skin pain was 4/10 on January 4."),
        pain("repeat", "The soreness was a four out of ten that January day.",
             name="skin soreness", reported_at=MAR),
        pain("later", "My skin now hurts at a 7/10.",
             observed_at=MAR, reported_at=MAR, attributes={"severity_0_10": 7}),
        pain("denial", "My skin didn't hurt at all on January 4.",
             negated=True, attributes={}),
        pain("family", "Dad said his skin pain was a 4/10.", subject="family:father"),
        pain("suggestion", "Maybe your skin pain was a 4 out of 10.",
             asserted_by="ai_suggestion"),
        pain("unknown-date", "My skin pain was 4/10.", observed_at=None, reported_at=None),
        pain("unmatched", "My skin felt itchy that day.", name="itch"),
    ]


def test_replay_preserves_longitudinal_observations_conflicts_and_evidence():
    first, repeat, later, denial, family, suggestion, undated, unmatched = accepted_facts()
    original = [first, repeat, later, denial, family, suggestion, undated, unmatched]
    snapshot = [fact.model_dump() for fact in original]
    result = run_reconciliation(ReconciliationInput(facts=original), replay=REPLAY)
    merged, *unchanged = result.facts

    assert unchanged == [later, denial, family, suggestion, undated, unmatched]
    assert merged.id not in {fact.id for fact in original}
    assert merged == first.model_copy(update={
        "id": merged.id, "evidence": first.evidence + repeat.evidence,
    })
    assert result.superseded_by == {first.id: merged.id, repeat.id: merged.id}
    assert result.contradictions == [(merged.id, denial.id)]
    assert [fact.model_dump() for fact in original] == snapshot


def test_rejects_ambiguous_input_ids():
    fact = accepted_facts()[0]
    with pytest.raises(ValueError, match="unique"):
        run_reconciliation(ReconciliationInput(facts=[fact, fact]), replay=REPLAY)


def test_single_fact_needs_no_model_and_keeps_null_timestamps():
    fact = accepted_facts()[-2]
    result = run_reconciliation(ReconciliationInput(facts=[fact]), replay=REPLAY)
    assert result.facts == [fact]
    assert result.facts[0].observed_at is None
    assert result.facts[0].reported_at is None
    assert result.superseded_by == {}
    assert result.contradictions == []


def test_contradictions_require_matching_subject_attribution_and_category(monkeypatch):
    first, _, _, denial, family, suggestion, *_ = accepted_facts()
    other_category = pain("condition", "Skin condition was described.", category="condition")
    monkeypatch.setattr("app.llm.complete", lambda agent, input, output_type, **kwargs: output_type(
        duplicates=[],
        contradictions=[
            (first.id, denial.id), (first.id, family.id),
            (first.id, suggestion.id), (first.id, other_category.id),
        ],
    ))

    result = run_reconciliation(ReconciliationInput(facts=[first, denial, family, suggestion, other_category]))

    assert result.contradictions == [(first.id, denial.id)]


def test_replacement_id_is_stable_and_timestamp_tracks_earliest_report(monkeypatch):
    earliest, later, *_ = accepted_facts()
    unknown = pain("missing-report-date", "My skin pain was a 4 out of 10.", reported_at=None)
    monkeypatch.setattr("app.llm.complete", lambda agent, input, output_type, **kwargs: output_type(
        duplicates=[[fact.id for fact in input.facts]], contradictions=[],
    ))

    original = ReconciliationInput(facts=[unknown, later, earliest])
    first = run_reconciliation(original)
    retry = run_reconciliation(original)
    reordered = run_reconciliation(ReconciliationInput(facts=[later, earliest, unknown]))

    assert first == retry
    assert first.superseded_by == reordered.superseded_by
    assert first.facts[0].reported_at == reordered.facts[0].reported_at == earliest.reported_at
