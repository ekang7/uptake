import logging
from collections import Counter
from collections.abc import Callable
from typing import Any

from pydantic import HttpUrl, TypeAdapter, ValidationError

from app.models import FollowUpQuestion, QuestionKind

logger = logging.getLogger(__name__)
http_url = TypeAdapter(HttpUrl)


def validate_questions(
    records: list[dict[str, Any]], *, open_gaps: set[str],
    messages: dict[str, str], fetched_pages: dict[str, str],
    is_allowed_url: Callable[[str], bool],
) -> tuple[list[FollowUpQuestion], list[dict[str, Any]]]:
    """Return grounded questions and rejected records; message IDs must be unambiguous keys."""
    accepted, rejected = [], []
    targeted: set[str] = set()
    ids = Counter(str(r.get("id", "")) for r in records if isinstance(r, dict))
    pages = {}
    for url, text in fetched_pages.items():
        try:
            pages[str(http_url.validate_python(url))] = text
        except ValidationError:
            continue
    for index, record in enumerate(records):
        try:
            if not isinstance(record, dict):
                raise ValueError("question record must be an object")
            question = FollowUpQuestion.model_validate(record)
            if ids[question.id] != 1:
                raise ValueError("duplicate question id")
            targets = set(question.target_field_ids)
            if targets - open_gaps or len(targets) != len(question.target_field_ids):
                raise ValueError("question targets must be distinct open gaps")
            if question.kind == QuestionKind.FORM_FILLING:
                if not targets:
                    raise ValueError("form question must target open gaps")
            elif not question.evidence_snippets:
                raise ValueError("context question needs paired evidence")
            if targeted.intersection(targets):
                raise ValueError("gap targeted more than once")
            for patient, source in question.evidence_snippets:
                if messages.get(patient.message_id) is None or patient.quote not in messages[patient.message_id]:
                    raise ValueError("patient quote is not present in referenced message")
                url = str(source.source_url)
                if not is_allowed_url(url) or url not in pages or source.quote not in pages[url]:
                    raise ValueError("source quote is not grounded in an allowed fetched page")
            if any(not is_allowed_url(str(url)) for url in question.sources):
                raise ValueError("source URL is not allowed")
        except (ValidationError, ValueError, TypeError):
            logger.warning("Rejected ungrounded question at batch index %d", index)
            rejected.append(record)
        else:
            accepted.append(question)
            targeted.update(targets)
    return accepted, rejected
