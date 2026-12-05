import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import llm
from app.agents.simulated_patient import (
    PromptOut, RecordedAnswer, VerifyOut, run_simulated_patient,
)
from app.models import Answer, FollowUpQuestion, Gap, SimulatedPatientIn

ROOT = Path(__file__).resolve().parents[2]
PATIENTS = ROOT / "fixtures" / "patients"
sys.path.append(str(ROOT))  # for evals/

from evals.loop_eval import score  # noqa: E402


def ask(pid, *questions):
    """`questions` are (text, answer_type, choices); returns the answers in order."""
    record = (PATIENTS / pid / "record.json").read_text()
    qs = [
        FollowUpQuestion(id=f"q{i}", kind="form_filling", text=text, answer_type=kind,
                         choices=choices, clinical_rationale="hidden", priority=1)
        for i, (text, kind, choices) in enumerate(questions)
    ]
    answers = run_simulated_patient(SimulatedPatientIn(record=record, questions=qs)).answers
    assert [a.question_id for a in answers] == [q.id for q in qs]
    return answers


def test_answers_from_the_record_and_dont_know_when_silent():
    cream, since, fever, job = ask(
        "p01",
        ("Which creams or medicines do you use for your skin?", "free_text", None),
        ("Have you had atopic dermatitis since you were a child?", "yes_no", None),
        ("In the past month, have you had a fever?", "yes_no", None),
        ("What do you do for work?", "free_text", None),
    )
    assert "hydrocortisone" in cream.value.lower()
    assert since.value is True
    assert fever.terminal == job.terminal == "dont_know"


def test_never_names_an_undiagnosed_condition():
    story, = ask("p03", ("What skin problem are you having, and what do you think it is?", "free_text", None))
    assert story.value and "hidradenitis" not in story.value.lower()


def test_family_history_is_not_the_patients_own_and_opt_out_choice_is_terminal():
    own, family, sun = ask(
        "p10",
        ("Are your own toenails thick or crumbling?", "yes_no", None),
        ("Does anyone in your family have nail problems?", "yes_no", None),
        ("How often do you use sunscreen?", "choice", ["Daily", "Sometimes", "Never", "Not sure"]),
    )
    assert own.value is not True
    assert family.value is True
    assert sun.terminal == "dont_know"


@pytest.mark.parametrize(
    "kind, recorded, expected",
    [
        ("free_text", {"value": "x", "quotes": ["loratadine"]}, {"value": "x"}),
        ("free_text", {"value": "x", "quotes": ["invented"]}, {"terminal": "dont_know"}),
        ("free_text", {"value": "x", "quotes": ["medications"]}, {"terminal": "dont_know"}),  # a key
        ("free_text", {"value": "x"}, {"terminal": "dont_know"}),
        ("free_text", {"value": "x", "quotes": ["loratadine", "invented"]}, {"terminal": "dont_know"}),
        ("yes_no", {"value": "yes", "quotes": ["loratadine"]}, {"terminal": "dont_know"}),
        ("scale", {"value": True, "quotes": ["loratadine"]}, {"terminal": "dont_know"}),
        ("scale", {"value": 11, "quotes": ["loratadine"]}, {"terminal": "dont_know"}),
        ("date", {"value": "July 2026", "quotes": ["loratadine"]}, {"terminal": "dont_know"}),
        ("date", {"value": "2026-07-01", "quotes": ["loratadine"]}, {"value": "2026-07-01"}),
        ("choice", {"value": "Other", "quotes": ["loratadine"]}, {"terminal": "dont_know"}),
        ("choice", {"value": "Prefer not to say"}, {"terminal": "prefer_not_to_say"}),
        ("free_text", None, {"terminal": "dont_know"}),  # question skipped by the model
        ("choice", {"value": ["Not sure"], "quotes": ["loratadine"]}, {"terminal": "dont_know"}),
        ("choice", {"value": ["Prefer not to say"], "quotes": ["loratadine"]}, {"terminal": "prefer_not_to_say"}),
        ("choice", {"value": ["A", "Prefer not to say"], "quotes": ["loratadine"]}, {"terminal": "dont_know"}),
    ],
)
def test_gate(monkeypatch, kind, recorded, expected):
    answers = [RecordedAnswer(question_id="q0", **recorded)] if recorded else []
    # The verifier approves everything, so only the code gate is under test.
    monkeypatch.setattr(llm, "complete", lambda agent, i, out: (
        PromptOut(answers=answers) if out is PromptOut else VerifyOut(supported_question_ids=["q0"])
    ))
    choices = ["A", "Not sure", "Prefer not to say"] if kind == "choice" else None
    answer, = ask("p10", ("?", kind, choices))
    assert answer.model_dump(exclude_none=True) == {"question_id": "q0", **expected}


def test_real_but_unrelated_quote_is_not_support(monkeypatch):
    """The answering call is faked; the verification call replays a recorded model response."""
    real, sent = llm.complete, []
    wrong = RecordedAnswer(question_id="q0", value=True, quotes=["thick yellow crumbling toenails"])
    right = RecordedAnswer(question_id="q1", value=True, quotes=["thick yellow crumbling toenails"])

    def complete(agent, i, out):
        if out is PromptOut:
            return PromptOut(answers=[wrong, right])
        sent.append(i)
        return real(agent, i, out)

    monkeypatch.setattr(llm, "complete", complete)
    own, mother = ask(
        "p10",
        ("Are your own toenails thick or crumbling?", "yes_no", None),
        ("Does your mother have thick or crumbling toenails?", "yes_no", None),
    )
    assert own.terminal == "dont_know" and mother.value is True
    # The whole record value is checked, so a trimmed quote cannot hide whose it is.
    assert sent[0].claims[0].evidence == ["derm.history: mother has thick yellow crumbling toenails"]


def test_loop_score_counts_opt_outs_separately():
    answers = [Answer(question_id="a", value="x", field_ids=["f1"], message_id="m"),
               Answer(question_id="b", terminal="dont_know", field_ids=["f2"], message_id="m")]
    gaps = [Gap(field_id="f2", reason="missing"), Gap(field_id="f3", reason="missing")]
    got = score([], answers, gaps, {"f1", "f2", "f3", "f4"}, asked=2, escalated=False)
    assert (got["completeness"], got["completeness_closed"]) == (0.25, 0.5)
    assert (got["answered"], got["dont_know"], got["questions_to_completion"]) == (1, 1, None)
    vague = [Gap(field_id="f1", reason="vague")]
    assert score([], answers[:1], vague, {"f1"}, 1, False)["completeness"] == 0
    assert score([], answers, gaps[:1], {"f1", "f2"}, 2, False)["questions_to_completion"] == 2
    # An opt-out on a vague field (its gap is cleared) closes it without substantive credit.
    fact = SimpleNamespace(superseded_by=None, field_ids=["f2"])
    got = score([fact], answers[1:], [], {"f2"}, 1, False)
    assert (got["completeness"], got["completeness_closed"], got["completed"]) == (0, 1, 1)
    # No gaps listed but nothing covered is not completion.
    assert score([], [], [], {"f1"}, 0, False)["completed"] == 0


def test_prompt_input_has_no_provider_fields(monkeypatch):
    sent = []
    monkeypatch.setattr(llm, "complete", lambda agent, i, out: sent.append(i) or PromptOut(answers=[]))
    ask("p10", ("?", "free_text", None))
    assert "hidden" not in json.dumps(sent[0].model_dump())
