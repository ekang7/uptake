"""Screen selected transcripts or a new patient message before intake agents run."""

from collections.abc import Iterable, Iterator, Mapping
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


def _split_findings(
    message: SourceMessage, classification: SafetyClassification
) -> tuple[list[SafetyFinding], list[SafetyFinding]]:
    grounded = []
    ungrounded = []
    for finding in classification.findings:
        quote = _source_quote(message.text, finding.quote)
        if quote is None:
            ungrounded.append(finding)
        else:
            grounded.append(finding.model_copy(update={"quote": quote}))
    return grounded, ungrounded


def run_safety(
    messages: Iterable[SourceMessage],
    *,
    screened_at: datetime | None = None,
    preceding_questions: Mapping[str, SourceMessage] | None = None,
    settings: Settings | None = None,
    replay: Path | None = None,
    budget: llm.Budget | None = None,
    record: Path | None = None,
) -> SafetyResult:
    """Pass only selected messages, or the new message batch. Any failure blocks intake."""
    screened_at = screened_at if screened_at is not None else datetime.now(UTC)
    archive_cutoff = screened_at.astimezone(UTC) - timedelta(days=30)
    previous: dict[tuple[Source, str], tuple[SourceMessage, list[SafetyFlag]]] = {}
    flags: list[SafetyFlag] = []
    options = dict(settings=settings, replay=replay, budget=budget, record=record, synthetic=record is not None)
    for message in messages:
        chat = (message.source, message.chat_id)
        previous_message, previous_flags = previous.get(chat, (None, []))
        if preceding_questions is not None and message.id in preceding_questions:
            previous_message, previous_flags = preceding_questions[message.id], []
        case = SafetyInput(message=message, previous_message=previous_message, screened_at=screened_at)
        classification = llm.complete("safety", case, SafetyClassification, **options)
        if classification.findings and message.role != Role.USER:
            raise llm.CompletionError("Safety finding cited an assistant message")
        matches, mismatches = _split_findings(message, classification)
        if mismatches:
            evidence_error = "Safety evidence quote did not match the screened message"
            if previous_message is None:
                raise llm.CompletionError(evidence_error)
            target_only = case.model_copy(update={"previous_message": None})
            retry = llm.complete("safety", target_only, SafetyClassification, **options)
            recovered, retry_mismatches = _split_findings(message, retry)
            if not recovered or retry_mismatches:
                raise llm.CompletionError(evidence_error)
            retry_statuses = {(finding.category, finding.status) for finding in recovered}
            for finding in mismatches:
                category_status = (finding.category, finding.status)
                if category_status in retry_statuses:
                    continue
                prior_quote = _source_quote(previous_message.text, finding.quote)
                if prior_quote is None or not any(
                    category_status == (flag.category, flag.status)
                    and (
                        _source_quote(flag.evidence.quote, prior_quote) is not None
                        or _source_quote(prior_quote, flag.evidence.quote) is not None
                    )
                    for flag in previous_flags
                ):
                    raise llm.CompletionError(evidence_error)
            matches.extend(recovered)
        seen = set()
        message_flags = []
        for finding in [*_rule_matches(case), *matches]:
            key = (finding.category, finding.status, finding.quote)
            if key in seen:
                continue
            seen.add(key)
            message_flags.append(SafetyFlag(
                category=finding.category,
                status=finding.status,
                evidence=FactEvidence(chat_id=message.chat_id, message_id=message.id, quote=finding.quote),
            ))
        previous[chat] = (message, message_flags)
        # Keep the original statuses for context-quote recovery on the next message.
        archival = (
            message.source != Source.UPTAKE and message.timestamp is not None
            and message.timestamp <= archive_cutoff
        )
        if archival:
            anchored = {
                (flag.category, flag.evidence.quote): flag.model_copy(update={"status": SafetyStatus.HISTORICAL})
                for flag in message_flags
            }
            flags.extend(anchored.values())
        else:
            flags.extend(message_flags)
    return SafetyResult(flags=flags)


def escalation_messages(result: SafetyResult) -> list[str]:
    categories = {flag.category for flag in result.flags if flag.status == SafetyStatus.ESCALATED}
    messages = []
    if categories - {RedFlagCategory.SUICIDAL_IDEATION}:
        messages.append(PHYSICAL_ESCALATION)
    if RedFlagCategory.SUICIDAL_IDEATION in categories:
        messages.append(CRISIS_ESCALATION)
    return messages
