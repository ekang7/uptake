"""Extract candidate facts per conversation and enforce evidence before intake."""

from collections import Counter
from pathlib import Path
from typing import Any
from uuid import uuid4

from .. import llm
from ..config import Settings
from ..models import (
    AssertedBy,
    ClinicalFact,
    CodeSystem,
    Contract,
    FactCategory,
    FactEvidence,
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
        candidates = llm.complete(
            "extraction",
            ExtractionInput(messages=messages),
            ExtractionCandidates,
            settings=settings,
            replay=replay,
            record=record,
            synthetic=synthetic,
            budget=budget,
            max_input_tokens=max_input_tokens,
            max_output_tokens=max_output_tokens,
        )
        records = [fact.model_dump(mode="json") for fact in candidates.facts]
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
