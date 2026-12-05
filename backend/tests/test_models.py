import pytest
from pydantic import ValidationError

from app.models import ClinicalFact, FollowUpQuestion


@pytest.fixture
def fact():
    return {
        "id": "fact-1",
        "category": "symptom",
        "name": "itching",
        "attributes": {"severity_0_10": 4, "custom_attribute": "synthetic detail"},
        "negated": False,
        "subject": "family:grandparent",
        "asserted_by": "patient",
        "certainty": "confirmed",
        "reported_at": "2026-01-01T12:00:00Z",
        "evidence": [{"chat_id": "chat-1", "message_id": "msg-1", "quote": "It was itchy."}],
    }


def test_clinical_fact_retains_evidence_and_custom_attributes(fact):
    validated = ClinicalFact.model_validate(fact)

    assert validated.evidence[0].message_id == "msg-1"
    assert validated.attributes.model_dump()["custom_attribute"] == "synthetic detail"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("reported_at", "2026-01-01T12:00:00"),
        ("observed_at", "2026-01-01T12:00:00"),
        ("attributes", {"severity_0_10": 11}),
        ("attributes", {"severity_0_10": "4"}),
        ("subject", "family:"),
        ("asserted_by", "assistant"),
        ("evidence", []),
    ],
)
def test_invalid_clinical_fact(fact, field, value):
    with pytest.raises(ValidationError, match=field):
        ClinicalFact.model_validate({**fact, field: value})


@pytest.mark.parametrize("kind", ["form_filling", "context_enriching"])
def test_question_candidates_can_be_parsed_before_grounding(kind):
    candidate = FollowUpQuestion(
        id="question-1",
        kind=kind,
        text="When did the itching start?",
        answer_type="free_text",
        target_field_ids=[],
        clinical_rationale="Clarify timing.",
        evidence_snippets=[],
        sources=[],
        priority=1,
    )

    assert candidate.kind == kind
    assert candidate.target_field_ids == candidate.evidence_snippets == []
