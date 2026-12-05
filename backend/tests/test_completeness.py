import pytest

from app import llm
from app.agents import completeness
from app.agents.completeness import PROFILE_FIELDS, VaguenessOut, run_completeness
from app.intake_form import target_field_ids
from app.models import Answer, ClinicalFact, CompletenessIn, Contradiction, Evidence

HPI = "subjective.presenting_concern.history_of_present_illness"
RASH = "subjective.presenting_concern.rash_history"
NAIL = "subjective.condition_specific_history.nail_symptoms"


def fact(id, *field_ids, **extra):
    return ClinicalFact(
        id=id, category="symptom", name="rash", negated=False, subject="self",
        asserted_by="patient", certainty="confirmed", field_ids=list(field_ids),
        evidence=[Evidence(chat_id="c", message_id=id, quote="rash")], **extra,
    )


def answer(field_id, **kw):
    return Answer(question_id="q", field_ids=[field_id], message_id="m", **kw)


def model_says(monkeypatch, *vague):
    seen = []

    def fake(agent, input, output_type):
        seen.extend(c.field_id for c in input.fields)
        return VaguenessOut(vague_field_ids=list(vague))

    monkeypatch.setattr(completeness, "complete", fake)
    return seen


def reasons(**kw):
    return {g.field_id: g.reason for g in run_completeness(CompletenessIn(**kw)).gaps}


def test_nothing_known_is_all_missing_without_a_model_call(monkeypatch):
    monkeypatch.setattr(completeness, "complete", lambda *a: pytest.fail("model called"))
    got = reasons(facts=[])
    assert list(got) == [f for f in target_field_ids() if f not in PROFILE_FIELDS]
    assert set(got.values()) == {"missing"}


def test_profile_fields_are_never_gaps():
    assert PROFILE_FIELDS <= set(target_field_ids())
    assert not PROFILE_FIELDS & set(reasons(facts=[]))


def test_facts_answers_and_superseded(monkeypatch):
    seen = model_says(monkeypatch, HPI, NAIL, "made.up")
    got = run_completeness(CompletenessIn(
        facts=[fact("a", HPI), fact("b", NAIL, superseded_by="a")],
        answers=[answer(RASH, value="yes")],
    ))
    gaps = {g.field_id: g for g in got.gaps}
    assert seen == [HPI, RASH]
    assert gaps[HPI].reason == "vague" and gaps[HPI].current_evidence[0].message_id == "a"
    assert gaps[NAIL].reason == "missing"  # superseded fact, and the model cannot override
    assert RASH not in gaps and "made.up" not in gaps


def test_contradiction_and_terminal_answer(monkeypatch):
    seen = model_says(monkeypatch)
    facts = [fact("a", HPI, RASH), fact("b", HPI)]
    contradictions = [Contradiction(fact_ids=["a", "b"], field_ids=[HPI], description="onset")]
    got = reasons(facts=facts, contradictions=contradictions)
    assert got[HPI] == "contradictory" and seen == [RASH]

    closed = reasons(
        facts=facts, contradictions=contradictions,
        answers=[answer(HPI, terminal="dont_know"), answer(NAIL, terminal="prefer_not_to_say")],
    )
    assert HPI not in closed and NAIL not in closed


@pytest.mark.parametrize("value", ["", "  \n", [], [" "]])
def test_blank_answer_does_not_cover_a_field(monkeypatch, value):
    monkeypatch.setattr(completeness, "complete", lambda *a: pytest.fail("model called"))
    assert reasons(facts=[], answers=[answer(RASH, value=value)])[RASH] == "missing"


@pytest.mark.parametrize("value", [False, 0])
def test_false_and_zero_are_answers(monkeypatch, value):
    seen = model_says(monkeypatch)
    assert RASH not in reasons(facts=[], answers=[answer(RASH, value=value)])
    assert seen == [RASH]


def test_contradiction_evidence_is_the_conflicting_facts(monkeypatch):
    model_says(monkeypatch)
    got = run_completeness(CompletenessIn(
        facts=[fact("a", HPI), fact("b", RASH), fact("unrelated", HPI)],
        contradictions=[Contradiction(fact_ids=["a", "b"], field_ids=[HPI], description="onset")],
    ))
    gap = next(g for g in got.gaps if g.field_id == HPI)
    assert [e.message_id for e in gap.current_evidence] == ["a", "b"]


@pytest.mark.parametrize("patient", ["p01", "p02"])
def test_recorded_gaps_match_labels(patient, monkeypatch):
    monkeypatch.syspath_prepend(str(llm.ROOT))
    from evals.metrics_gaps import labelled_input

    checker_input, expected = labelled_input(llm.ROOT / "fixtures" / "patients" / patient)
    got = {(g.field_id, g.reason) for g in run_completeness(checker_input).gaps}
    assert got == expected
