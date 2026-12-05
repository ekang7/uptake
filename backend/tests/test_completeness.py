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
AI_CONTEXT = "patient_notes.conditions_researched_or_ai_suggested"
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


def message(id, text, *, role="user"):
    return SourceMessage(
        id=id, chat_id="follow-up", chat_title="", role=role, source="uptake",
        timestamp=None, text=text,
    )


def test_missing_and_irrelevant_facts_skip_model(monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("Missing fields should never reach the specificity model")

    monkeypatch.setattr(llm, "complete", fail)
    gaps = run_completeness(CompletenessInput(facts=[
        fact("unmapped"),
        fact("blank-onset", onset=" "),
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
    gaps = {gap.field_id: gap for gap in run_completeness(input)}
    assert gaps[NAME].reason == "missing"
    assert gaps[HPI].reason == "contradictory"
    assert gaps[NAME].terminal_answer_status == gaps[HPI].terminal_answer_status == status
    assert gaps[NAME].current_evidence[0].quote == "I can't answer that."
    askable = {gap.field_id for gap in gaps.values() if gap.terminal_answer_status is None}
    assert askable.isdisjoint({HPI, NAME})


@pytest.mark.parametrize("ids", [[], [HPI, HPI], [CLINICIAN]])
def test_rejects_incomplete_duplicate_or_unknown_model_fields(monkeypatch, ids):
    monkeypatch.setattr(llm, "complete", lambda *args, **kwargs: SpecificityResult(
        fields=[{"field_id": field_id, "status": "sufficient"} for field_id in ids]
    ))
    with pytest.raises(llm.CompletionError, match="each submitted field exactly once"):
        run_completeness(CompletenessInput(facts=[fact("early", onset="May")]))


def test_exact_agreement_penalizes_wrong_reason_and_unlabeled_ids(tmp_path, monkeypatch):
    (tmp_path / "patient.json").write_text(json.dumps({"fields": {
        HPI: {"expected": "gap", "reason": "vague"},
        FAMILY: {"expected": "known", "reason": None},
        NAME: {"expected": "gap", "reason": "missing", "answer_status": "prefer_not_to_say"},
    }}))
    monkeypatch.setattr(llm, "complete", lambda *args, **kwargs: pytest.fail("Unexpected model call"))
    gaps = run_completeness(CompletenessInput(
        facts=[], questions=[question("name", NAME)],
        messages=[message("terminal", "I prefer not to say.")],
        answers=[Answer(question_id="name", message_id="terminal", status="prefer_not_to_say")],
    ))
    terminal_gap = next(gap for gap in gaps if gap.field_id == NAME)
    predicted = [
        Gap(field_id=HPI, reason="missing", current_evidence=[]),
        terminal_gap,
        Gap(field_id=CLINICIAN, reason="missing", current_evidence=[]),
    ]
    assert score_completeness({"patient": predicted}, tmp_path) == {
        "completeness_agreement": 0.5, "completeness_samples": 4,
    }
    with pytest.raises(ValueError, match="every labeled patient"):
        score_completeness({}, tmp_path)


def test_contradiction_only_marks_fields_mapped_to_conflicting_attribute(tmp_path, monkeypatch):
    mapping = tmp_path / "map.yaml"
    mapping.write_text(f"symptom:\n  - {NAME}\nsymptom.onset:\n  - {HPI}\n")

    def complete(agent, request, output, **kwargs):
        assert [field.field_id for field in request.fields] == [NAME]
        return output(fields=[{"field_id": NAME, "status": "vague"}])

    monkeypatch.setattr(llm, "complete", complete)
    gaps = {gap.field_id: gap for gap in run_completeness(CompletenessInput(
        facts=[fact("first", onset="May"), fact("second", onset="January")],
        contradictions=[("first", "second")],
    ), map_path=mapping)}
    assert gaps[NAME].reason == "vague"
    assert gaps[HPI].reason == "contradictory"


@pytest.mark.parametrize(("field_id", "message_id", "quote", "known"), [
    (NAME, "patient", "My name is Jane.", True),
    (NAME, "patient", "my name is Jane.", False),
    (NAME, "unknown", "My name is Jane.", False),
    (NAME, "assistant", "Your name is Jane.", False),
    (AI_CONTEXT, "assistant", "Consider eczema.", True),
])
def test_transcript_can_fill_unmapped_fields_with_literal_role_checked_quotes(
    monkeypatch, field_id, message_id, quote, known
):
    def complete(agent, request, output, **kwargs):
        assert {field.field_id for field in request.fields} == load_intake_form().target_fields.keys()
        assert [msg.id for msg in request.transcript] == ["patient", "assistant"]
        return output(fields=[
            {
                "field_id": field.field_id,
                "status": "sufficient" if field.field_id == field_id else "missing",
                "evidence": [{"chat_id": "follow-up", "message_id": message_id, "quote": quote}]
                if field.field_id == field_id else [],
            }
            for field in request.fields
        ])

    monkeypatch.setattr(llm, "complete", complete)
    gaps = run_completeness(CompletenessInput(facts=[], transcript=[
        message("patient", "My name is Jane."),
        message("assistant", "Your name is Jane. Consider eczema.", role="assistant"),
    ]))
    assert (field_id not in {gap.field_id for gap in gaps}) is known


def test_bad_answer_reference_does_not_discard_valid_answers(monkeypatch):
    def complete(agent, request, output, **kwargs):
        assert [field.field_id for field in request.fields] == [NAME]
        assert len(request.fields[0].answers) == 1
        return output(fields=[{"field_id": NAME, "status": "sufficient"}])

    monkeypatch.setattr(llm, "complete", complete)
    gaps = run_completeness(CompletenessInput(
        facts=[], questions=[question("name", NAME)],
        messages=[message("good", "My name is Jane."), message("bad", "Jane.", role="assistant")],
        answers=[
            Answer(question_id="unknown", message_id="good", value="Jane"),
            Answer(question_id="name", message_id="bad", value="Jane"),
            Answer(question_id="name", message_id="good", value="Jane"),
        ],
    ))
    assert NAME not in {gap.field_id for gap in gaps}


def test_real_answer_after_opt_out_is_scored(monkeypatch):
    def complete(agent, request, output, **kwargs):
        field, = request.fields
        answer, = field.answers
        assert field.field_id == NAME
        assert answer.evidence.quote == "A later answer"
        return output(fields=[{"field_id": NAME, "status": "vague", "evidence": [answer.evidence]}])

    monkeypatch.setattr(llm, "complete", complete)
    gaps = run_completeness(CompletenessInput(
        facts=[], questions=[question("name", NAME)],
        messages=[message("first", "Prefer not to say"), message("later", "A later answer")],
        answers=[
            Answer(question_id="name", message_id="first", status="prefer_not_to_say"),
            Answer(question_id="name", message_id="later", value="A later answer"),
        ],
    ))
    gap = next(gap for gap in gaps if gap.field_id == NAME)
    assert gap.reason == "vague"
    assert gap.terminal_answer_status is None
    assert [evidence.message_id for evidence in gap.current_evidence] == ["later"]
