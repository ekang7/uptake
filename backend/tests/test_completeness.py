import json

import pytest

from app import llm
from app.agents.completeness import CompletenessInput, SpecificityResult, run_completeness
from app.eval_completeness import score_completeness
from app.intake_form import load_intake_form
from app.models import Answer, ClinicalFact, FollowUpQuestion, Gap, SourceMessage

HPI = "subjective.presenting_concern.history_of_present_illness"
FAMILY = "subjective.treatment_and_background.family_history"
NAME = "patient_information.patient_details.name"
CLINICIAN = "objective.vitals.temperature"


def fact(id, *, category="symptom", subject="self", asserted_by="patient", **attributes):
    return ClinicalFact(
        id=id, category=category, name="rash", attributes=attributes, negated=False,
        subject=subject, asserted_by=asserted_by, certainty="confirmed", reported_at=None,
        evidence=[{"chat_id": "chat", "message_id": id, "quote": f"Report {id}"}],
    )


def question(id, *fields):
    return FollowUpQuestion(
        id=id, kind="form_filling", text="Can you clarify?", answer_type="free_text",
        target_field_ids=list(fields), clinical_rationale="Intake field",
        evidence_snippets=[], sources=[], priority=1,
    )


def message(id, text):
    return SourceMessage(
        id=id, chat_id="follow-up", chat_title="", role="user", source="uptake",
        timestamp=None, text=text,
    )


def test_missing_and_irrelevant_facts_skip_model(monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("Missing fields should never reach the specificity model")

    monkeypatch.setattr(llm, "complete", fail)
    gaps = run_completeness(CompletenessInput(facts=[
        fact("unmapped"),
        fact("blank-onset", onset=" "),
        fact("ai", asserted_by="ai_suggestion", onset="May"),
        fact("other", subject="other", onset="May"),
    ]))
    assert [gap.field_id for gap in gaps] == list(load_intake_form().target_fields)
    assert all(gap.reason == "missing" and not gap.current_evidence for gap in gaps)


def test_specificity_retains_mapped_fact_and_answer_quotes(monkeypatch):
    def complete(agent, request, output, **kwargs):
        assert agent == "completeness"
        assert output is SpecificityResult
        fields = {field.field_id: field for field in request.fields}
        assert fields.keys() == {HPI, FAMILY, NAME}
        assert fields[HPI].facts[0].mapping_key == "symptom.onset"
        assert fields[FAMILY].facts[0].fact.subject == "family:mother"
        assert fields[NAME].answers[0].evidence.quote == "People call me J."
        return output(fields=[
            {"field_id": NAME, "status": "vague"},
            {"field_id": FAMILY, "status": "sufficient"},
            {"field_id": HPI, "status": "vague"},
        ])

    monkeypatch.setattr(llm, "complete", complete)
    gaps = {
        gap.field_id: gap for gap in run_completeness(CompletenessInput(
            facts=[fact("early", onset="a while ago"), fact("relative", category="family_history", subject="family:mother")],
            questions=[question("name", NAME, CLINICIAN)],
            answers=[Answer(question_id="name", message_id="nickname", value="J")],
            messages=[message("nickname", "People call me J.")],
        ))
    }
    assert FAMILY not in gaps and CLINICIAN not in gaps
    assert gaps[HPI].reason == gaps[NAME].reason == "vague"
    assert [item.quote for item in gaps[HPI].current_evidence] == ["Report early"]
    assert gaps[NAME].current_evidence[0].chat_id == "follow-up"


@pytest.mark.parametrize("status", ["dont_know", "prefer_not_to_say", "not_applicable"])
def test_reconciled_contradiction_and_terminal_answer_skip_model(monkeypatch, status):
    def fail(*args, **kwargs):
        pytest.fail("Resolved terminal answers and known contradictions need no model call")

    monkeypatch.setattr(llm, "complete", fail)
    input = CompletenessInput(
        facts=[fact("first", onset="May"), fact("second", onset="January")],
        contradictions=[("first", "second")],
    )
    gap = next(gap for gap in run_completeness(input) if gap.field_id == HPI)
    assert gap.reason == "contradictory"
    assert [item.message_id for item in gap.current_evidence] == ["first", "second"]
    input.questions = [question("onset", HPI, NAME)]
    input.messages = [message("terminal", "I can't answer that.")]
    input.answers = [Answer(question_id="onset", message_id="terminal", status=status)]
    assert {gap.field_id for gap in run_completeness(input)}.isdisjoint({HPI, NAME})


@pytest.mark.parametrize("ids", [[], [HPI, HPI], [CLINICIAN]])
def test_rejects_incomplete_duplicate_or_unknown_model_fields(monkeypatch, ids):
    monkeypatch.setattr(llm, "complete", lambda *args, **kwargs: SpecificityResult(
        fields=[{"field_id": field_id, "status": "sufficient"} for field_id in ids]
    ))
    with pytest.raises(llm.CompletionError, match="each submitted field exactly once"):
        run_completeness(CompletenessInput(facts=[fact("early", onset="May")]))


def test_exact_agreement_penalizes_wrong_reason_and_unlabeled_ids(tmp_path):
    (tmp_path / "patient.json").write_text(json.dumps({"fields": {
        HPI: {"expected": "gap", "reason": "vague"},
        FAMILY: {"expected": "known", "reason": None},
        NAME: {"expected": "gap", "reason": "missing", "answer_status": "prefer_not_to_say"},
    }}))
    predicted = [
        Gap(field_id=HPI, reason="missing", current_evidence=[]),
        Gap(field_id=NAME, reason="missing", current_evidence=[]),
        Gap(field_id=CLINICIAN, reason="missing", current_evidence=[]),
    ]
    assert score_completeness({"patient": predicted}, tmp_path) == {
        "completeness_agreement": 0.5, "completeness_samples": 4,
    }
    with pytest.raises(ValueError, match="every labeled patient"):
        score_completeness({}, tmp_path)
