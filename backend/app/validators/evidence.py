import re
from collections import defaultdict
from collections.abc import Iterator
from typing import Any

from pydantic import ValidationError

from app.models import ClinicalFact, SourceMessage


def source_spans(text: str) -> Iterator[str]:
    # shortcut: punctuation splitting also splits abbreviations, use sentence tokenization if this obscures evidence.
    for segment in re.split(r"[\r\n]+|(?<=[.!?])[^\S\r\n]+", text):
        quote = segment.strip()
        if quote:
            yield quote


def validate_facts(
    records: list[dict[str, Any]], messages: list[SourceMessage]
) -> tuple[list[ClinicalFact], list[dict[str, Any]]]:
    """Return valid facts and original rejected records for metric evaluation."""
    by_id: dict[str, list[SourceMessage]] = defaultdict(list)
    for message in messages:
        by_id[message.id].append(message)

    accepted, rejected = [], []
    for record in records:
        try:
            fact = ClinicalFact.model_validate(record)
            for evidence in fact.evidence:
                matches = [m for m in by_id.get(evidence.message_id, []) if m.chat_id == evidence.chat_id]
                if len(matches) != 1 or not evidence.quote.strip() or evidence.quote not in matches[0].text:
                    raise ValueError("evidence must cite one matching message and an exact quote")
        except (ValidationError, ValueError, TypeError):
            rejected.append(record)
        else:
            accepted.append(fact)
    return accepted, rejected
