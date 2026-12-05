"""Portal chat (SPEC §3[A], [F]): patient answers become SourceMessages."""

from datetime import UTC, date, datetime

from app.models import AnswerSubmission, FollowUpQuestion, SourceMessage, portal_message_id

TERMINAL = {
    "prefer_not_to_say": "Prefer not to say",
    "dont_know": "Not sure",
    "not_applicable": "Doesn't apply",
}


def _render(question: FollowUpQuestion, answer: AnswerSubmission) -> str:
    """The answer as text. Raises ValueError if the value does not fit the question."""
    if answer.terminal:
        return TERMINAL[answer.terminal]
    value, kind = answer.value, question.answer_type
    if kind == "yes_no" and isinstance(value, bool):
        return "Yes" if value else "No"
    if kind == "scale" and type(value) is int and 0 <= value <= 10:
        return f"{value} out of 10"
    if kind == "choice":
        picked = value if isinstance(value, list) else [value]
        if picked and all(p in (question.choices or []) for p in picked):
            return ", ".join(picked)
    if kind in ("date", "free_text") and isinstance(value, str) and value.strip():
        if kind == "date":
            date.fromisoformat(value)
        return value.strip()
    raise ValueError(f"invalid {kind} answer for question {question.id}")


def normalize(answer: AnswerSubmission) -> AnswerSubmission:
    """An opt-out sent as a value (the choice list offers "Not sure") is still terminal."""
    value = answer.value
    if isinstance(value, list) and len(value) == 1:
        value = value[0]
    for terminal, label in TERMINAL.items():
        if isinstance(value, str) and value.strip().casefold() == label.casefold():
            return AnswerSubmission(question_id=answer.question_id, terminal=terminal)
    return answer


def answer_message(
    session_id: str, question: FollowUpQuestion, answer: AnswerSubmission
) -> SourceMessage:
    """The question is kept in the text: a bare "yes" can be neither screened nor extracted."""
    return SourceMessage(
        id=portal_message_id(),
        source="portal",
        chat_id=f"portal-{session_id}",
        chat_title="Uptake follow-up",
        role="user",
        timestamp=datetime.now(UTC),
        # The answer has its own line, so the screener's whole-sentence rules still apply to it.
        text=f"{question.text}\nMy answer:\n{_render(question, answer)}",
    )
