import logging
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from pydantic import HttpUrl, TypeAdapter, ValidationError

from app.models import FollowUpQuestion, QuestionKind

logger = logging.getLogger(__name__)
http_url = TypeAdapter(HttpUrl)


def validate_questions(
    records: list[dict[str, Any]], *, open_gaps: set[str],
    messages: Mapping[str, str | Sequence[str]], fetched_pages: dict[str, str],
    is_allowed_url: Callable[[str], bool],
    is_allowed_patient_text: Callable[[str], bool] | None = None,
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
            if is_allowed_patient_text is not None and not all(
                is_allowed_patient_text(text) for text in (question.text, *(question.choices or []))
            ):
                raise ValueError("question contains diagnostic or prescribing language")
            targets = set(question.target_field_ids)
            if targets - open_gaps or len(targets) != len(question.target_field_ids):
                raise ValueError("question targets must be distinct open gaps")
            if question.kind == QuestionKind.FORM_FILLING:
                if not targets:
                    raise ValueError("form question must target open gaps")
            elif targets or not question.evidence_snippets:
                raise ValueError("context question needs paired evidence and no targets")
            if targeted.intersection(targets):
                raise ValueError("gap targeted more than once")
            for patient, source in question.evidence_snippets:
                excerpts = messages.get(patient.message_id, ())
                if isinstance(excerpts, str):
                    excerpts = (excerpts,)
                if not any(patient.quote in excerpt for excerpt in excerpts):
                    raise ValueError("patient quote is not present in supplied evidence")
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
