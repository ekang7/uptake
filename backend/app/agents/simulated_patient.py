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
    quotes: list[str] = []  # record text that supports `value`


class PromptOut(Model):
    answers: list[RecordedAnswer]


class Claim(Model):
    question_id: str
    question: str
    answer: bool | int | str | list[str]
    evidence: list[str]  # whole record values holding the quotes, as "path: value"


class VerifyIn(Model):
    claims: list[Claim]


class VerifyOut(Model):
    supported_question_ids: list[str]


def _leaves(node, path=""):
    if isinstance(node, dict):
        for key, child in node.items():
            yield from _leaves(child, f"{path}.{key}" if path else key)
    elif isinstance(node, list):
        for child in node:
            yield from _leaves(child, path)
    else:
        yield path, str(node)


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


def _opt_out(value) -> TerminalAnswer | None:
    return OPT_OUTS.get(str(value).strip().lower().replace("’", "'"))


def _evidence(quotes: list[str], facts: list[tuple[str, str]]) -> list[str]:
    """Empty unless every quote is found in some record value."""
    found = [[f"{path}: {v}" for path, v in facts if quote_in(v, quote)] for quote in quotes]
    return list(dict.fromkeys(e for hits in found for e in hits)) if all(found) else []


def _check(a: RecordedAnswer | None, q: FollowUpQuestion, facts: list[tuple[str, str]]) -> AnswerSubmission:
    """An answer without a quote from one record value, or of the wrong type, is "don't know"."""
    terminal: TerminalAnswer = "dont_know"
    if a:
        picked = a.value if isinstance(a.value, list) else [a.value]
        opt_outs = [_opt_out(v) for v in picked]
        if a.terminal:
            terminal = a.terminal
        elif any(opt_outs):  # alone it is an opt-out; mixed with real choices it is unusable
            terminal = opt_outs[0] if len(picked) == 1 else "dont_know"
        elif _evidence(a.quotes, facts) and _fits(a.value, q):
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
    answers = [_check(by_id.get(q.id), q, facts) for q in input.questions]

    # A real quote can still be about someone else or say the opposite: a second call judges that.
    claims = [
        Claim(question_id=q.id, question=q.text, answer=a.value,
              evidence=_evidence(by_id[q.id].quotes, facts))
        for q, a in zip(input.questions, answers)
        if not a.terminal
    ]
    if claims:
        ok = set(llm.complete("simulated_patient", VerifyIn(claims=claims), VerifyOut).supported_question_ids)
        answers = [
            a if a.terminal or a.question_id in ok
            else AnswerSubmission(question_id=a.question_id, terminal="dont_know")
            for a in answers
        ]
    return SimulatedPatientOut(answers=answers)
