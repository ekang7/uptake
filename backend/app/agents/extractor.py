"""Extract candidate facts per conversation and enforce evidence before intake."""

import re
from collections import Counter
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import AwareDatetime

from .. import llm
from ..config import Settings
from ..models import (
    AssertedBy,
    ClinicalFact,
    CodeSystem,
    Contract,
    FactCategory,
    FactEvidence,
    NonBlank,
    NormalizedCode,
    Role,
    Source,
    SourceMessage,
)
from ..tools import clinical_tables
from ..validators.evidence import validate_facts


class ExtractionInput(Contract):
    messages: list[SourceMessage]


class CandidateFact(ClinicalFact):
    evidence: list[FactEvidence]


class ExtractionCandidates(Contract):
    facts: list[CandidateFact]


class SpanMessage(Contract):
    chat_id: NonBlank
    id: NonBlank
    role: Role
    timestamp: AwareDatetime | None
    spans: dict[str, str]


class SpanInput(Contract):
    messages: list[SpanMessage]


class SpanCitation(Contract):
    chat_id: NonBlank
    message_id: NonBlank
    span_id: NonBlank


class SpanCandidateFact(ClinicalFact):
    # Keep empty candidates visible so raw evidence validation counts them as invalid.
    evidence: list[SpanCitation]


class SpanCandidates(Contract):
    facts: list[SpanCandidateFact]


def _span_input(
    messages: list[SourceMessage], identities: Counter,
) -> tuple[SpanInput, dict[str, tuple[FactEvidence, Role]]]:
    span_messages = []
    offered = {}
    next_id = 1
    for message in messages:
        spans = {}
        # shortcut: punctuation splitting also splits abbreviations, use sentence tokenization if this obscures evidence.
        for segment in re.split(r"[\r\n]+|(?<=[.!?])[^\S\r\n]+", message.text):
            quote = segment.strip()
            if not quote:
                continue
            span_id = f"s{next_id}"
            spans[span_id] = quote
            next_id += 1
            if identities[message.chat_id, message.id] == 1:
                offered[span_id] = (FactEvidence(
                    chat_id=message.chat_id, message_id=message.id, quote=quote,
                ), message.role)
        span_messages.append(SpanMessage(
            chat_id=message.chat_id, id=message.id, role=message.role, timestamp=message.timestamp, spans=spans,
        ))
    return SpanInput(messages=span_messages), offered


def _evidence_records(
    candidates: SpanCandidates, offered: dict[str, tuple[FactEvidence, Role]],
) -> list[dict[str, Any]]:
    records = []
    for fact in candidates.facts:
        record = fact.model_dump(mode="json")
        role = Role.ASSISTANT if fact.asserted_by == AssertedBy.AI_SUGGESTION else Role.USER
        for index, citation in enumerate(fact.evidence):
            match = offered.get(citation.span_id)
            if match is None:
                continue
            evidence, source_role = match
            if (citation.chat_id, citation.message_id, role) == (evidence.chat_id, evidence.message_id, source_role):
                record["evidence"][index] = evidence.model_dump(mode="json")
        # Unresolved citations keep their original selector and fail the same raw evidence validator.
        records.append(record)
    return records


class ExtractionResult(Contract):
    facts: list[ClinicalFact]
    raw_records: list[dict[str, Any]]


def _normalized_code(fact: ClinicalFact) -> NormalizedCode | None:
    term = fact.name.strip()
    if len(term) > 120 or not any(term.casefold() in item.quote.casefold() for item in fact.evidence):
        return None
    if fact.category == FactCategory.CONDITION:
        table, system = "icd10cm", CodeSystem.ICD10CM
    elif fact.category == FactCategory.MEDICATION:
        table, system = "rxterms", CodeSystem.RXNORM
    else:
        return None
    try:
        matches = clinical_tables.search(table, term)
    except clinical_tables.ClinicalTableError:
        return None
    codes = {
        (code, item.display)
        for item in matches
        if item.display.strip().casefold() == term.casefold()
        and (code := item.code if table == "icd10cm" else item.rxnorm_id)
        and code.strip()
    }
    if len(codes) == 1:
        code, display = codes.pop()
        return NormalizedCode(system=system, code=code, display=display)
    return None


def run_extraction(
    input: ExtractionInput,
    *,
    settings: Settings | None = None,
    replay: Path | None = None,
    record: Path | None = None,
    synthetic: bool = False,
    budget: llm.Budget | None = None,
    max_input_tokens: int | None = None,
    max_output_tokens: int = 8192,
) -> ExtractionResult:
    conversations: dict[tuple[Source, str], list[SourceMessage]] = {}
    identities = Counter((message.chat_id, message.id) for message in input.messages)
    for message in sorted(input.messages, key=lambda item: (item.timestamp is None, item.timestamp)):
        conversations.setdefault((message.source, message.chat_id), []).append(message)

    facts, raw_records = [], []
    for messages in conversations.values():
        options = dict(
            settings=settings, replay=replay, record=record, synthetic=synthetic,
            budget=budget, max_input_tokens=max_input_tokens, max_output_tokens=max_output_tokens,
        )
        legacy_input = ExtractionInput(messages=messages)
        if replay is not None and llm.has_replay_fixture("extraction", legacy_input, ExtractionCandidates, replay):
            legacy = llm.complete("extraction", legacy_input, ExtractionCandidates, **options)
            records = [fact.model_dump(mode="json") for fact in legacy.facts]
        else:
            span_input, offered = _span_input(messages, identities)
            candidates = llm.complete(
                "extraction", span_input, SpanCandidates, prompt_name="extractor_spans", strict_tool=True, **options,
            )
            records = _evidence_records(candidates, offered)
        raw_records.extend(records)
        # Citations omit the provider, so identity must also be unique across conversations.
        unambiguous = [message for message in messages if identities[message.chat_id, message.id] == 1]
        grounded, _ = validate_facts(records, unambiguous)
        order = {message.id: index for index, message in enumerate(messages)}
        accepted = []
        for fact in grounded:
            role = Role.ASSISTANT if fact.asserted_by == AssertedBy.AI_SUGGESTION else Role.USER
            indices = [order[item.message_id] for item in fact.evidence]
            if any(messages[index].role != role for index in indices):
                continue
            first = min(indices)
            # Only explicitly synthetic terms can be sent to the external lookup.
            code = _normalized_code(fact) if synthetic and replay is None else None
            accepted.append((first, fact.model_copy(update={
                "id": uuid4().hex,
                "reported_at": messages[first].timestamp,
                "normalized_code": code,
            })))
        facts.extend(fact for _, fact in sorted(accepted, key=lambda item: item[0]))
    return ExtractionResult(facts=facts, raw_records=raw_records)
