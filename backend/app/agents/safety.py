"""Screen selected transcripts or a new patient message before intake agents run."""

from collections.abc import Iterable, Iterator
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import AwareDatetime, TypeAdapter

from .. import llm
from ..config import Settings
from ..models import (
    Contract,
    FactEvidence,
    NonBlank,
    RedFlagCategory,
    Role,
    SafetyFlag,
    SafetyResult,
    SafetyStatus,
    Source,
    SourceMessage,
)

PHYSICAL_ESCALATION = "Call your local emergency number now. In the United States, call 911."
CRISIS_ESCALATION = (
    "In the United States and its territories, call or text 988 for the Suicide & Crisis Lifeline. "
    "If you are in immediate physical danger, call your local emergency number now."
)


class SafetyRule(Contract):
    category: RedFlagCategory
    triggers: list[NonBlank]
    current_statements: list[NonBlank]
    references: list[str]


@cache
def _rules() -> list[SafetyRule]:
    path = llm.ROOT / "schemas" / "red_flags.yaml"
    return TypeAdapter(list[SafetyRule]).validate_python(yaml.safe_load(path.read_text(encoding="utf-8")))


class SafetyInput(Contract):
    message: SourceMessage
    previous_message: SourceMessage | None
    screened_at: AwareDatetime


class SafetyFinding(Contract):
    category: RedFlagCategory
    status: Literal[SafetyStatus.HISTORICAL, SafetyStatus.ESCALATED]
    quote: NonBlank


class SafetyClassification(Contract):
    findings: list[SafetyFinding]


def _rule_matches(case: SafetyInput) -> Iterator[SafetyFinding]:
    message = case.message
    if message.role != Role.USER:
        return
    # Older imports need temporal interpretation, even when the original wording was present tense.
    if message.timestamp is not None and case.screened_at - message.timestamp >= timedelta(days=1):
        return
    # shortcut: exact standalone statements only, add more vetted statements when coverage expands.
    statement = " ".join(message.text.casefold().replace("’", "'").split()).rstrip(".!")
    for rule in _rules():
        if statement in rule.current_statements:
            yield SafetyFinding(category=rule.category, status=SafetyStatus.ESCALATED, quote=message.text)


def _source_quote(text: str, quote: str) -> str | None:
    if quote in text:
        return quote
    start = text.replace("’", "'").find(quote.replace("’", "'"))
    if start == -1:
        return None
    return text[start:start + len(quote)]


def _literal_findings(message: SourceMessage, classification: SafetyClassification) -> list[SafetyFinding]:
    return [
        finding.model_copy(update={"quote": quote})
        for finding in classification.findings
        if (quote := _source_quote(message.text, finding.quote)) is not None
    ]


def run_safety(
    messages: Iterable[SourceMessage],
    *,
    screened_at: datetime | None = None,
    settings: Settings | None = None,
    replay: Path | None = None,
    budget: llm.Budget | None = None,
) -> SafetyResult:
    """Pass only selected messages, or the new message batch. Any failure blocks intake."""
    screened_at = screened_at if screened_at is not None else datetime.now(UTC)
    previous: dict[tuple[Source, str], SourceMessage] = {}
    flags: list[SafetyFlag] = []
    for message in messages:
        chat = (message.source, message.chat_id)
        case = SafetyInput(message=message, previous_message=previous.get(chat), screened_at=screened_at)
        previous[chat] = message
        options = dict(settings=settings, replay=replay, budget=budget)
        classification = llm.complete("safety", case, SafetyClassification, **options)
        if classification.findings and message.role != Role.USER:
            raise llm.CompletionError("Safety finding cited an assistant message")
        matches = _literal_findings(message, classification)
        if len(matches) != len(classification.findings):
            evidence_error = "Safety evidence quote did not match the screened message"
            if case.previous_message is None:
                raise llm.CompletionError(evidence_error)
            target_only = case.model_copy(update={"previous_message": None})
            retry = llm.complete("safety", target_only, SafetyClassification, **options)
            recovered = _literal_findings(message, retry)
            if not recovered or len(recovered) != len(retry.findings):
                raise llm.CompletionError(evidence_error)
            matches.extend(recovered)
        seen = set()
        for finding in [*_rule_matches(case), *matches]:
            key = (finding.category, finding.status, finding.quote)
            if key in seen:
                continue
            seen.add(key)
            flags.append(SafetyFlag(
                category=finding.category,
                status=finding.status,
                evidence=FactEvidence(chat_id=message.chat_id, message_id=message.id, quote=finding.quote),
            ))
    return SafetyResult(flags=flags)


def escalation_messages(result: SafetyResult) -> list[str]:
    categories = {flag.category for flag in result.flags if flag.status == SafetyStatus.ESCALATED}
    messages = []
    if categories - {RedFlagCategory.SUICIDAL_IDEATION}:
        messages.append(PHYSICAL_ESCALATION)
    if RedFlagCategory.SUICIDAL_IDEATION in categories:
        messages.append(CRISIS_ESCALATION)
    return messages
