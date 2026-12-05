"""Extract candidate facts per conversation and enforce evidence before intake."""

import re
from collections import Counter
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import AwareDatetime, create_model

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
from ..validators.evidence import source_spans, validate_facts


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


class SpanProvenance(Contract):
    asserted_by: AssertedBy
    evidence: list[NonBlank]


RoleBoundCandidate = create_model(
    "RoleBoundCandidate",
    __base__=Contract,
    **{name: (field.annotation, field) for name, field in ClinicalFact.model_fields.items()
       if name not in {"asserted_by", "evidence"}},
    provenance=(SpanProvenance, ...),
)


class RoleBoundCandidates(Contract):
    facts: list[RoleBoundCandidate]


def _span_input(
    messages: list[SourceMessage], identities: Counter, *, deduplicate: bool = False,
) -> tuple[SpanInput, dict[str, tuple[FactEvidence, Role]]]:
    span_messages = []
    offered = {}
    next_id = 1
    for message in messages:
        spans = {}
        seen_quotes = set()
        for quote in source_spans(message.text):
            if deduplicate and quote in seen_quotes:
                continue
            seen_quotes.add(quote)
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


def _role_bound_schema(offered: dict[str, tuple[FactEvidence, Role]]) -> dict[str, Any]:
    schema = RoleBoundCandidates.model_json_schema()
    branches = []
    for role, attributions in (
        (Role.USER, [AssertedBy.PATIENT.value, AssertedBy.CLINICIAN_REPORTED.value]),
        (Role.ASSISTANT, [AssertedBy.AI_SUGGESTION.value]),
    ):
        allowed = [span_id for span_id, (_, speaker) in offered.items() if speaker == role]
        if allowed:
            branches.append({
                "type": "object",
                "properties": {
                    "asserted_by": {"type": "string", "enum": attributions},
                    "evidence": {"type": "array", "items": {"type": "string", "enum": allowed}, "minItems": 1},
                },
                "required": ["asserted_by", "evidence"],
                "additionalProperties": False,
            })
    schema["$defs"]["SpanProvenance"] = {"anyOf": branches}
    return schema


def _role_bound_records(
    candidates: RoleBoundCandidates, offered: dict[str, tuple[FactEvidence, Role]],
) -> list[dict[str, Any]]:
    records = []
    for fact in candidates.facts:
        record = fact.model_dump(mode="json")
        provenance = record.pop("provenance")
        role = Role.ASSISTANT if fact.provenance.asserted_by == AssertedBy.AI_SUGGESTION else Role.USER
        evidence = []
        for span_id in provenance["evidence"]:
            match = offered.get(span_id)
            evidence.append(
                match[0].model_dump(mode="json") if match is not None and match[1] == role else {"span_id": span_id}
            )
        # Keep unresolved selectors in each raw candidate for the exact evidence validator.
        records.append(dict(record, asserted_by=provenance["asserted_by"], evidence=evidence))
    return records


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


def _family_subject(subject: str) -> str:
    if not subject.startswith("family:"):
        return subject
    relation = subject.removeprefix("family:").casefold()
    sibling = re.fullmatch(r"(?:older|younger) (sister|brother)|(sister|brother) (?:older|younger)", relation)
    if sibling:
        return f"family:{sibling[1] or sibling[2]}"
    branch = re.fullmatch(r"(aunt|uncle) (?:(maternal|paternal)|\((maternal|paternal)\))", relation)
    if branch:
        return f"family:{branch[2] or branch[3]} {branch[1]}"
    return subject


def _duplicates_clinician_condition(fact: ClinicalFact, diagnoses: list[ClinicalFact]) -> bool:
    if fact.category != FactCategory.CONDITION or fact.asserted_by != AssertedBy.PATIENT:
        return False
    # shortcut: only exact names and trailing location qualifiers are recognized until facts carry concept IDs.
    name = fact.name.partition("(")[0].strip().casefold()
    subject = _family_subject(fact.subject)
    for diagnosis in diagnoses:
        if (subject, fact.negated, fact.observed_at, fact.certainty) != (
            _family_subject(diagnosis.subject), diagnosis.negated, diagnosis.observed_at, diagnosis.certainty,
        ):
            continue
        diagnosis_name = diagnosis.name.partition("(")[0].strip().casefold()
        if not diagnosis_name or not (
            name == diagnosis_name or name.startswith((f"{diagnosis_name} on ", f"{diagnosis_name} in "))
        ):
            continue
        named = re.compile(rf"(?<!\w){re.escape(diagnosis_name)}(?!\w)", re.IGNORECASE)
        shared = [evidence for evidence in fact.evidence if evidence in diagnosis.evidence]
        if any(named.search(evidence.quote) for evidence in shared) and not any(
            named.search(evidence.quote) for evidence in fact.evidence if evidence not in shared
        ):
            return True
    return False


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


def _span_records(
    messages: list[SourceMessage], identities: Counter, *, replay: Path | None, **options: Any,
) -> tuple[list[dict[str, Any]], bool]:
    if replay is not None:
        old_input, old_offered = _span_input(messages, identities)
        if llm.has_replay_fixture(
            "extraction", old_input, SpanCandidates, replay, prompt_name="extractor_spans",
        ):
            old = llm.complete(
                "extraction", old_input, SpanCandidates, replay=replay, prompt_name="extractor_spans", **options,
            )
            return _evidence_records(old, old_offered), False
    span_input, offered = _span_input(messages, identities, deduplicate=True)
    if not offered:
        return [], True
    candidates = llm.complete(
        "extraction", span_input, RoleBoundCandidates, replay=replay, prompt_name="extractor_provenance",
        strict_tool=True, tool_schema=_role_bound_schema(offered), **options,
    )
    return _role_bound_records(candidates, offered), True


def run_extraction(
    input: ExtractionInput,
    *,
    settings: Settings | None = None,
    replay: Path | None = None,
    record: Path | None = None,
    synthetic: bool = False,
    budget: llm.Budget | None = None,
    max_input_tokens: int | None = None,
    max_output_tokens: int | None = None,
) -> ExtractionResult:
    conversations: dict[tuple[Source, str], list[SourceMessage]] = {}
    identities = Counter((message.chat_id, message.id) for message in input.messages)
    for message in sorted(input.messages, key=lambda item: (item.timestamp is None, item.timestamp)):
        conversations.setdefault((message.source, message.chat_id), []).append(message)

    facts, raw_records = [], []
    for messages in conversations.values():
        options = dict(
            settings=settings, replay=replay, record=record, synthetic=synthetic,
            budget=budget, max_input_tokens=max_input_tokens,
            max_output_tokens=8192 if max_output_tokens is None else max_output_tokens,
        )
        legacy_input = ExtractionInput(messages=messages)
        legacy_replay = replay is not None and llm.has_replay_fixture(
            "extraction", legacy_input, ExtractionCandidates, replay,
        )
        if legacy_replay:
            legacy = llm.complete("extraction", legacy_input, ExtractionCandidates, **options)
            records = [fact.model_dump(mode="json") for fact in legacy.facts]
            role_bound = False
        else:
            try:
                records, role_bound = _span_records(messages, identities, **options)
            except llm.CompletionError as error:
                if replay is not None or max_output_tokens is not None or error.kind != llm.FailureKind.OUTPUT_LIMIT:
                    raise
                # The provider confirmed truncation and its usage is settled. Repeat only this conversation.
                options["max_output_tokens"] = 12_288
                records, role_bound = _span_records(messages, identities, **options)
        raw_records.extend(records)
        # Citations omit the provider, so identity must also be unique across conversations.
        unambiguous = [message for message in messages if identities[message.chat_id, message.id] == 1]
        grounded, _ = validate_facts(records, unambiguous)
        if not legacy_replay:
            diagnoses = [
                fact for fact in grounded
                if fact.asserted_by == AssertedBy.CLINICIAN_REPORTED and fact.category == FactCategory.CONDITION
            ]
            grounded = [fact for fact in grounded if not _duplicates_clinician_condition(fact, diagnoses)]
            for index, fact in enumerate(grounded):
                subject = _family_subject(fact.subject)
                category = fact.category
                if fact.asserted_by == AssertedBy.AI_SUGGESTION:
                    if role_bound and category == FactCategory.SYMPTOM:
                        category = FactCategory.CONDITION
                elif subject.startswith("family:") and (
                    category == FactCategory.CONDITION or (role_bound and category == FactCategory.PROCEDURE)
                ):
                    category = FactCategory.FAMILY_HISTORY
                grounded[index] = fact.model_copy(update={"subject": subject, "category": category})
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
