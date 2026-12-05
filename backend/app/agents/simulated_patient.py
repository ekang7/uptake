"""Simulated patient (SPEC §5): answers follow-up questions from the hidden record only."""

import json
from datetime import date

from app import llm
from app.models import (
    AnswerSubmission, FollowUpQuestion, Model, PatientQuestion, SimulatedPatientIn,
    SimulatedPatientOut, TerminalAnswer, quote_in,
)

# Question choices that are opt-outs, so they are counted as such and not as answers.
OPT_OUTS: dict[str, TerminalAnswer] = {
    "not sure": "dont_know",
    "don't know": "dont_know",
    "prefer not to say": "prefer_not_to_say",
    "not applicable": "not_applicable",
}


class PromptIn(Model):
    record: str
    questions: list[PatientQuestion]  # what a patient sees: no rationale, no field ids


class RecordedAnswer(Model):
    question_id: str
    value: bool | int | str | list[str] | None = None
    terminal: TerminalAnswer | None = None
    quote: str | None = None  # record text that supports `value`


class PromptOut(Model):
    answers: list[RecordedAnswer]


def _leaves(node):
    if isinstance(node, (dict, list)):
        for child in node.values() if isinstance(node, dict) else node:
            yield from _leaves(child)
    else:
        yield str(node)


def _fits(value, q: FollowUpQuestion) -> bool:
    match q.answer_type:
        case "yes_no":
            return type(value) is bool
        case "scale":
            return type(value) is int and 0 <= value <= 10
        case "date":  # the portal accepts ISO dates only
            try:
                return bool(date.fromisoformat(value))
            except (TypeError, ValueError):
                return False
        case "choice":
            picked = value if isinstance(value, list) else [value]
            return bool(picked) and all(v in (q.choices or []) for v in picked)
        case _:
            return isinstance(value, str) and bool(value.strip())


def _check(a: RecordedAnswer | None, q: FollowUpQuestion, facts: list[str]) -> AnswerSubmission:
    """An answer without a quote from one record value, or of the wrong type, is "don't know"."""
    terminal: TerminalAnswer = "dont_know"
    if a:
        opt_out = OPT_OUTS.get(str(a.value).strip().lower().replace("’", "'"))
        if a.terminal or opt_out:
            terminal = a.terminal or opt_out
        elif a.quote and any(quote_in(f, a.quote) for f in facts) and _fits(a.value, q):
            return AnswerSubmission(question_id=q.id, value=a.value)
    return AnswerSubmission(question_id=q.id, terminal=terminal)


def run_simulated_patient(input: SimulatedPatientIn) -> SimulatedPatientOut:
    """One answer per question, in question order. `record` is a record.json document."""
    facts = list(_leaves(json.loads(input.record)))
    seen = set(PatientQuestion.model_fields)
    prompt_in = PromptIn(
        record=input.record,
        questions=[PatientQuestion(**q.model_dump(include=seen)) for q in input.questions],
    )
    out = llm.complete("simulated_patient", prompt_in, PromptOut)
    by_id = {a.question_id: a for a in out.answers}
    return SimulatedPatientOut(answers=[_check(by_id.get(q.id), q, facts) for q in input.questions])
