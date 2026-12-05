import pytest

from app import orchestrator as flow
from app.agents.question_gen import QuestionRound
from app.agents.reconciler import ReconciliationResult
from app.config import Settings
from app.models import ClinicalFact, FollowUpQuestion, Gap, SafetyResult
from test_orchestrator import NOW, question


@pytest.mark.parametrize(("question_cap", "round_cap", "new_count", "reserve"), [
    (4, 4, 3, True),   # Only two questions remain after the first two.
    (20, 2, 5, True),  # Only one five-question round remains.
    (20, 4, 2, False),
    (20, 4, 0, False),  # An unresolved field can receive a clarification.
])
def test_followup_reserves_scarce_slots_for_unasked_targets(monkeypatch, question_cap, round_cap, new_count, reserve):
    monkeypatch.setattr(flow, "MAX_QUESTIONS", question_cap)
    monkeypatch.setattr(flow, "MAX_ROUNDS", round_cap)
    old = "previously_asked"
    new = [f"unasked.{i}" for i in range(new_count)]
    gaps = [Gap(field_id=field, reason="vague", current_evidence=[]) for field in [old, *new]]
    gaps.append(Gap(field_id="skipped", reason="missing", current_evidence=[], terminal_answer_status="dont_know"))
    monkeypatch.setattr(flow, "run_completeness", lambda *args, **kwargs: gaps)
    source = flow.portal_message("chat", "message", "I have a rash.", NOW)
    public_url = "https://medlineplus.gov/rashes.html"
    research = FollowUpQuestion(
        id="context", kind="context_enriching", text="When does it bother you?", answer_type="free_text",
        target_field_ids=[], priority=1, clinical_rationale="Clarify timing.",
        evidence_snippets=[[{"message_id": source.id, "quote": "rash"},
                            {"source_url": public_url, "quote": "Timing can vary."}]],
        sources=[public_url],
    )
    calls = []

    def generate(request, **kwargs):
        fields = [gap.field_id for gap in request.gaps]
        calls.append((request.research_topic, fields))
        if len(calls) == 1:
            questions = [question(old), research]
        elif reserve:
            questions = [question(field, priority=2 if index == 0 else 1) for index, field in enumerate(fields)]
        else:
            questions = [question(old, text="Which part of the earlier answer is unclear?")]
        return QuestionRound(questions=questions, raw_count=len(questions))

    monkeypatch.setattr(flow, "run_question_generation", generate)
    orchestrator = flow.Orchestrator(settings=Settings(_env_file=None))
    reconciled = ReconciliationResult(facts=[ClinicalFact(
        id="fact", category="symptom", name="rash", attributes={}, negated=False, subject="self",
        asserted_by="patient", certainty="confirmed", reported_at=NOW,
        evidence=[{"chat_id": "chat", "message_id": "message", "quote": "rash"}],
    )])
    intake = flow.InteractiveIntake(selection=[], state="EXTRACTED", transcript=[source], safety=SafetyResult())
    orchestrator._check(intake, reconciled)
    orchestrator._check(intake, reconciled)

    assert calls[0] == ("rash", [old, *new])
    assert any(q.kind == "context_enriching" for q in intake.batches[0])
    assert calls[1] == ((None, new) if reserve else ("rash", [old, *new]))
    targets = [q.target_field_ids[0] for q in intake.batches[1]]
    if reserve:
        capacity = min(flow.ROUND_SIZE, question_cap - len(intake.batches[0]))
        assert targets == (new[1:] + new[:1])[:capacity]
    else:
        assert targets == [old]
