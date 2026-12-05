"""Find open intake fields while retaining the evidence that informs each gap."""

import logging
import re
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Literal

from pydantic import AwareDatetime, Field, StrictInt

from .. import llm
from ..config import Settings
from ..intake_form import SCHEMAS_DIR, load_fact_field_map, load_intake_form
from ..models import (
    Answer,
    AnswerStatus,
    AssertedBy,
    ClinicalFact,
    Contract,
    FactEvidence,
    FactId,
    FieldId,
    FollowUpQuestion,
    Gap,
    GapReason,
    QuestionKind,
    Role,
    SourceMessage,
)
from ..validators.evidence import source_spans


logger = logging.getLogger(__name__)
_AI_CONTEXT_FIELD = "patient_notes.conditions_researched_or_ai_suggested"
_MEASUREMENTS = "patient_notes.patient_reported_measurements_and_results"
_NUMBER = re.compile(
    r"\d|\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    r"(?:thir|four|fif|six|seven|eigh|nine)teen|twenty|thirty|forty|fifty|sixty|seventy|"
    r"eighty|ninety|hundred|thousand|half|quarter|dozen|pair|couple|twice)\b", re.I,
)
_REGULARITY = re.compile(r"(?:irregular(?:ly)?|regular(?:ly)?|usually|often|sometimes|always|"
                         r"daily|weekly|monthly|yearly|annually)", re.I)
_SEVERITY_SCORE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:/|out of)\s*10", re.I)
_CALENDAR_RATE = re.compile(r"(?:times?\s+)?(?:a|an|each|every|per|/)\s*(?:hour|day|week|month|year)\b", re.I)
_OBSERVED_COUNT = re.compile(r"\b(?:counted|measured|detected)\b", re.I)
_HABIT = re.compile(r"\b(?:habits?|routines?|schedules?)\b", re.I)
_RESULT_CONTEXT = re.compile(r"\b(?:tests?|tested|readings?|measured|tracing)\b", re.I)


class CompletenessInput(Contract):
    facts: list[ClinicalFact]
    contradictions: list[tuple[FactId, FactId]] = Field(default_factory=list)
    questions: list[FollowUpQuestion] = Field(default_factory=list)
    answers: list[Answer] = Field(default_factory=list)
    messages: list[SourceMessage] = Field(default_factory=list)
    transcript: list[SourceMessage] = Field(default_factory=list)


class MappedFact(Contract):
    mapping_key: str
    fact: ClinicalFact


class FieldAnswer(Contract):
    answer: Answer
    evidence: FactEvidence


class FieldCandidates(Contract):
    field_id: FieldId
    facts: list[MappedFact]
    answers: list[FieldAnswer]


class SpecificityInput(Contract):
    fields: list[FieldCandidates]
    transcript: list[SourceMessage]


class FieldVerdict(Contract):
    field_id: FieldId
    status: Literal["sufficient", "missing", "vague", "contradictory"]
    evidence: list[FactEvidence] = Field(default_factory=list)


class SpecificityResult(Contract):
    fields: list[FieldVerdict]


class IndexedField(FieldCandidates):
    index: int


class IndexedEvidence(Contract):
    index: int
    quote: str
    role: Role | None
    timestamp: AwareDatetime | None


class IndexedSpecificityInput(Contract):
    fields: list[IndexedField]
    evidence: list[IndexedEvidence]


class AnsweredSpecificityInput(IndexedSpecificityInput):
    question_wording_for_answer_context_only: dict[str, str]


class IndexedVerdict(Contract):
    i: StrictInt
    s: Literal[0, 1, 2, 3]
    e: list[StrictInt]


class IndexedSpecificityResult(Contract):
    fields: list[IndexedVerdict]


class MappedVerdict(Contract):
    s: Literal[0, 1, 2, 3]
    e: list[StrictInt]


class MappedSpecificityResult(Contract):
    fields: dict[str, MappedVerdict]


class MeasurementVerdict(MappedVerdict):
    basis: Literal["none", "quantity", "named_test_result"]
    item: str
    value: str


class GroundedSpecificityResult(Contract):
    fields: dict[str, MappedVerdict | MeasurementVerdict]


def _is_history_value(
    fact: ClinicalFact, cite: FactEvidence, item: re.Pattern, value: str, rating: re.Match | None,
) -> bool:
    # Duration, symptom severity and drug doses have their own roles in the original fact.
    if fact.subject != "self" or fact.asserted_by == AssertedBy.AI_SUGGESTION or cite not in fact.evidence:
        return False
    if fact.category == "symptom":
        if rating and fact.attributes.severity_0_10 == float(rating[1]):
            return True
        return bool(item.search(fact.name) and value == fact.attributes.duration)
    if fact.category in ("medication", "supplement") and item.search(fact.name):
        extra = fact.attributes.model_extra or {}
        return value in (extra.get("dose"), extra.get("dosage"))
    return False


def _measurement_citations(
    verdict: MeasurementVerdict, evidence: list[FactEvidence], field: FieldCandidates, questions: dict[str, str],
    facts: list[ClinicalFact],
) -> list[FactEvidence]:
    item, value = verdict.item.strip(), verdict.value.strip()
    if not item or not value or item.casefold() == value.casefold() or verdict.basis == "none":
        return []
    if verdict.basis == "quantity" and not _NUMBER.search(value):
        return []
    item_anchor = re.compile(r"(?<!\w)" + re.escape(item) + r"(?!\w)")
    value_anchor = re.compile(r"(?<!\w)" + re.escape(value) + r"(?!\w)")
    rating = _SEVERITY_SCORE.fullmatch(value)
    matched = []
    for cite in evidence:
        occurrences = list(value_anchor.finditer(cite.quote))
        if not occurrences:
            continue
        if verdict.basis == "quantity" and any(
            _is_history_value(fact, cite, item_anchor, value, rating) for fact in facts
        ):
            continue
        # An extracted measurement can name the item using the same original citation.
        mapped_item = verdict.basis == "quantity" and any(
            mapped.mapping_key == "self_reported_measurement" and not mapped.fact.negated
            and mapped.fact.certainty == "confirmed" and cite in mapped.fact.evidence
            and item_anchor.search(mapped.fact.name) for mapped in field.facts
        )
        context = cite.quote
        if not (item_anchor.search(context) or mapped_item):
            asked = [questions.get(answer.answer.question_id, "") for answer in field.answers if answer.evidence == cite]
            context = next((f"{question} {cite.quote}" for question in asked if item_anchor.search(question)), "")
            if not context:
                continue
        # Routine histories can be regular or numbered without reporting a measured result.
        if (_REGULARITY.fullmatch(value) or _HABIT.search(item)) and not _RESULT_CONTEXT.search(context):
            continue
        # A calendar rate alone describes how often something happens. Accept a counted
        # observation or a frequency attributed to the same clinical item and source.
        if verdict.basis == "quantity" and (
            _CALENDAR_RATE.search(value)
            or all(_CALENDAR_RATE.match(cite.quote[pos.end():].lstrip()) for pos in occurrences)
        ):
            clinical_item = mapped_item or any(
                fact.category == "symptom" and fact.subject == "self" and fact.asserted_by != AssertedBy.AI_SUGGESTION
                and not fact.negated and cite in fact.evidence and item_anchor.search(fact.name) for fact in facts
            )
            if not (clinical_item or _OBSERVED_COUNT.search(context)):
                continue
        matched.append(cite)
    return matched


def _field_map_schema(keys: list[str], measurement: str | None = None) -> dict:
    schema = (GroundedSpecificityResult if measurement is not None else MappedSpecificityResult).model_json_schema()
    schema["properties"]["fields"] = {
        "type": "object",
        "properties": {key: {"$ref": "#/$defs/MeasurementVerdict" if key == measurement else "#/$defs/MappedVerdict"} for key in keys},
        "required": keys,
        "additionalProperties": False,
    }
    return schema


def _specificity_result(
    request: SpecificityInput, *, facts: list[ClinicalFact], question_wording: dict[str, str], replay: Path | None, **options: Any,
) -> SpecificityResult:
    if replay is not None and llm.has_replay_fixture("completeness", request, SpecificityResult, replay):
        return llm.complete("completeness", request, SpecificityResult, replay=replay, **options)

    sources = {(msg.chat_id, msg.id): msg for msg in request.transcript}
    offered: dict[tuple[str, str, str], Role | None] = {
        (msg.chat_id, msg.id, quote): msg.role for msg in request.transcript for quote in source_spans(msg.text)
    }
    transcript_refs = set(offered)
    per_field = []
    for field in request.fields:
        claims = [
            (item, Role.ASSISTANT if mapped.fact.asserted_by == AssertedBy.AI_SUGGESTION else Role.USER)
            for mapped in field.facts for item in mapped.fact.evidence
        ]
        claims.extend((answer.evidence, Role.USER) for answer in field.answers)
        refs = set()
        for item, role in claims:
            ref = (item.chat_id, item.message_id, item.quote)
            source = sources.get((item.chat_id, item.message_id))
            if source is not None:
                if item.quote not in source.text or source.role != role:
                    continue
                offered[ref] = source.role
            elif offered.setdefault(ref, role) != role:
                offered[ref] = None
            refs.add(ref)
        per_field.append(refs)
    refs = list(offered)
    evidence = []
    for index, (chat_id, message_id, quote) in enumerate(refs):
        source = sources.get((chat_id, message_id))
        evidence.append(IndexedEvidence(
            index=index, quote=quote, role=offered[chat_id, message_id, quote],
            timestamp=source.timestamp if source else None,
        ))
    wire = IndexedSpecificityInput(
        fields=[IndexedField(index=index, **field.model_dump()) for index, field in enumerate(request.fields)],
        evidence=evidence,
    )
    indexes = range(len(request.fields))
    measurement_key = None
    measurement_verdict = None
    if replay is not None and llm.has_replay_fixture(
        "completeness", wire, IndexedSpecificityResult, replay, prompt_name="completeness_indexed",
    ):
        result = llm.complete(
            "completeness", wire, IndexedSpecificityResult, replay=replay, prompt_name="completeness_indexed", **options,
        )
        if sorted(verdict.i for verdict in result.fields) != list(indexes):
            raise llm.CompletionError("Specificity result must cover each submitted field exactly once")
        indexed = result.fields
    else:
        keys = [str(index) for index in indexes]
        prompt = "completeness_scope"
        if replay is not None and llm.has_replay_fixture(
            "completeness", wire, MappedSpecificityResult, replay, prompt_name="completeness_map",
        ):
            prompt = "completeness_map"
        elif question_wording and (replay is None or not llm.has_replay_fixture(
            "completeness", wire, MappedSpecificityResult, replay, prompt_name=prompt,
        )):
            wire = AnsweredSpecificityInput(fields=wire.fields, evidence=wire.evidence,
                                         question_wording_for_answer_context_only=question_wording)
        measurement_key = next((str(field.index) for field in wire.fields if field.field_id == _MEASUREMENTS), None)
        if measurement_key is not None and (replay is None or not llm.has_replay_fixture(
            "completeness", wire, MappedSpecificityResult, replay, prompt_name=prompt,
        )):
            output = GroundedSpecificityResult
            prompt = "completeness_measurements"
        else:
            output = MappedSpecificityResult
            measurement_key = None
        mapped = llm.complete(
            "completeness", wire, output, replay=replay, prompt_name=prompt,
            strict_tool=True, tool_schema=_field_map_schema(keys, measurement_key), **options,
        )
        if mapped.fields.keys() != set(keys):
            raise llm.CompletionError("Specificity result must cover each submitted field exactly once")
        if measurement_key is not None:
            measurement_verdict = mapped.fields[measurement_key]
        indexed = [IndexedVerdict(i=index, s=mapped.fields[str(index)].s, e=mapped.fields[str(index)].e) for index in indexes]
    statuses = ("missing", "sufficient", "vague", "contradictory")
    verdicts = []
    for verdict in indexed:
        field_id = request.fields[verdict.i].field_id
        valid_ids = [
            evidence_id for evidence_id in verdict.e
            if 0 <= evidence_id < len(refs)
            and (refs[evidence_id] in transcript_refs or refs[evidence_id] in per_field[verdict.i])
            and (
                evidence[evidence_id].role == Role.USER
                or (field_id == _AI_CONTEXT_FIELD and evidence[evidence_id].role == Role.ASSISTANT)
            )
        ]
        # Incomplete or invalid support cannot establish a non-missing verdict.
        status_name = statuses[verdict.s] if valid_ids and len(set(valid_ids)) == len(verdict.e) else "missing"
        cited = [FactEvidence(chat_id=chat_id, message_id=message_id, quote=quote)
                 for chat_id, message_id, quote in (refs[evidence_id] for evidence_id in valid_ids)]
        if str(verdict.i) == measurement_key and status_name == "sufficient":
            if isinstance(measurement_verdict, MeasurementVerdict):
                field = request.fields[verdict.i]
                matched = _measurement_citations(measurement_verdict, cited, field, question_wording, facts)
                if not matched and len(cited) > 1:
                    adjacent = _adjacent_patient_quotes(cited, {key: [msg] for key, msg in sources.items()}, {})
                    matched = _measurement_citations(measurement_verdict, list(adjacent), field, question_wording, facts)
                cited = matched
            else:
                cited = []
            if not cited:
                status_name = "missing"
        verdicts.append(FieldVerdict(field_id=field_id, status=status_name, evidence=cited))
    return SpecificityResult(fields=verdicts)


def _adjacent_patient_quotes(
    citations: list[FactEvidence], messages: dict[tuple[str, str], list[SourceMessage]],
    portal: dict[str, list[SourceMessage]],
) -> Iterator[FactEvidence]:
    """Keep the literal span of neighboring selections as well as their individual citations."""
    positions: dict[tuple[str, str], list[tuple[int, int]]] = defaultdict(list)
    sources = {}
    for cite in citations:
        key = (cite.chat_id, cite.message_id)
        matches = [*messages.get(key, []), *(msg for msg in portal.get(cite.message_id, []) if msg.chat_id == cite.chat_id)]
        if len(matches) != 1 or matches[0].role != Role.USER:
            continue
        text = matches[0].text
        start = text.find(cite.quote)
        if start >= 0 and start == text.rfind(cite.quote):
            positions[key].append((start, start + len(cite.quote)))
            sources[key] = text
    for (chat_id, message_id), spans in positions.items():
        text = sources[(chat_id, message_id)]
        ordered = sorted(set(spans))
        first = 0
        for i, (_, end) in enumerate(ordered):
            if i + 1 < len(ordered) and text[end:ordered[i + 1][0]].isspace():
                continue
            if first < i:
                yield FactEvidence(chat_id=chat_id, message_id=message_id, quote=text[ordered[first][0]:end])
            first = i + 1


def run_completeness(
    input: CompletenessInput,
    *,
    form_path: Path = SCHEMAS_DIR / "intake_form.yaml",
    map_path: Path = SCHEMAS_DIR / "fact_field_map.yaml",
    settings: Settings | None = None,
    replay: Path | None = None,
    record: Path | None = None,
    synthetic: bool = False,
    budget: llm.Budget | None = None,
    max_input_tokens: int | None = None,
    max_output_tokens: int = 8192,
    sufficient_evidence: dict[FieldId, list[FactEvidence]] | None = None,
) -> list[Gap]:
    """Check mapped facts, follow-up answers and the selected source transcript."""
    form = load_intake_form(form_path)
    mapping = load_fact_field_map(form, map_path)
    targets = form.target_fields
    candidates = {
        field_id: FieldCandidates(field_id=field_id, facts=[], answers=[])
        for field_id in targets
    }
    for fact in input.facts:
        if fact.asserted_by == AssertedBy.AI_SUGGESTION:
            if _AI_CONTEXT_FIELD in candidates:
                candidates[_AI_CONTEXT_FIELD].facts.append(MappedFact(mapping_key=fact.category, fact=fact))
            continue
        if fact.subject != "self" and not (
            fact.category == "family_history" and fact.subject.startswith("family:")
        ):
            continue
        attribute_keys = [
            f"{fact.category}.{attribute}"
            for attribute, value in fact.attributes.model_dump(exclude_none=True).items()
            if not isinstance(value, str) or value.strip()
        ]
        for key in [fact.category, *attribute_keys]:
            for field_id in dict.fromkeys(mapping.get(key, [])):
                candidates[field_id].facts.append(MappedFact(mapping_key=key, fact=fact))

    questions = {question.id: question for question in input.questions}
    messages = defaultdict(list)
    for message in input.messages:
        messages[message.id].append(message)
    terminal: dict[FieldId, FieldAnswer] = {}
    for answer in input.answers:
        question = questions.get(answer.question_id)
        if question is None:
            logger.warning("Skipping answer to an unknown question")
            continue
        if question.kind != QuestionKind.FORM_FILLING:
            continue
        matches = messages[answer.message_id]
        if len(matches) != 1 or matches[0].role != Role.USER:
            logger.warning("Skipping form answer without a unique patient message")
            continue
        message = matches[0]
        evidence = FactEvidence(chat_id=message.chat_id, message_id=message.id, quote=message.text)
        for field_id in dict.fromkeys(question.target_field_ids):
            if field_id not in targets:
                continue
            candidates[field_id].answers.clear()
            if answer.status != AnswerStatus.ANSWERED:
                terminal[field_id] = FieldAnswer(answer=answer, evidence=evidence)
            else:
                terminal.pop(field_id, None)
                candidates[field_id].answers.append(FieldAnswer(answer=answer, evidence=evidence))

    # Transcripts can contain overlapping provider exports, so ambiguous citations cannot ground a verdict.
    by_ref: dict[tuple[str, str], list[SourceMessage]] = defaultdict(list)
    for message in input.transcript:
        by_ref[message.chat_id, message.id].append(message)
    transcript = [
        matches[0] for matches in by_ref.values()
        if len(matches) == 1 and matches[0].role in (Role.USER, Role.ASSISTANT)
    ]

    reasons: dict[str, GapReason] = {}
    citations: dict[str, list[FactEvidence]] = {}
    pending = []
    for field_id, field in candidates.items():
        by_key: dict[str, dict[FactId, object]] = defaultdict(dict)
        for mapped in field.facts:
            _, _, attribute = mapped.mapping_key.partition(".")
            if attribute:
                by_key[attribute][mapped.fact.id] = mapped.fact.attributes.model_dump()[attribute]
        if any(
            left in values and right in values and values[left] != values[right]
            for values in by_key.values()
            for left, right in input.contradictions
        ):
            reasons[field_id] = GapReason.CONTRADICTORY
        elif terminal.get(field_id) and not (field.facts or field.answers):
            reasons[field_id] = GapReason.MISSING
        elif field.facts or field.answers or transcript:
            pending.append(field)
        else:
            reasons[field_id] = GapReason.MISSING

    if pending:
        question_wording = {
            item.answer.question_id: questions[item.answer.question_id].text
            for field in pending for item in field.answers
        }
        result = _specificity_result(
            SpecificityInput(fields=pending, transcript=transcript), facts=input.facts, question_wording=question_wording,
            settings=settings, replay=replay, record=record, synthetic=synthetic,
            budget=budget, max_input_tokens=max_input_tokens, max_output_tokens=max_output_tokens,
        )
        verdicts = {field.field_id: field for field in result.fields}
        if len(verdicts) != len(result.fields) or verdicts.keys() != {field.field_id for field in pending}:
            raise llm.CompletionError("Specificity result must cover each submitted field exactly once")
        for field in pending:
            verdict = verdicts[field.field_id]
            supplied = {
                (item.chat_id, item.message_id, item.quote)
                for mapped in field.facts for item in mapped.fact.evidence
            }
            supplied.update(
                (item.evidence.chat_id, item.evidence.message_id, item.evidence.quote)
                for item in field.answers
            )
            verified = []
            for item in verdict.evidence:
                matches = by_ref.get((item.chat_id, item.message_id), [])
                if (item.chat_id, item.message_id, item.quote) in supplied or (
                    len(matches) == 1 and item.quote in matches[0].text and (
                        matches[0].role == Role.USER
                        or (field.field_id == _AI_CONTEXT_FIELD and matches[0].role == Role.ASSISTANT)
                    )
                ):
                    verified.append(item)
            status = verdict.status
            if status != "missing" and (
                len(verified) != len(verdict.evidence)
                or (not verified and (transcript or not supplied))
            ):
                status = "missing"
            if len(verified) > 1 and (question_wording or (status == "sufficient" and sufficient_evidence is not None)):
                verified = [*verified, *_adjacent_patient_quotes(verified, by_ref, messages)]
            if status == "sufficient":
                if sufficient_evidence is not None:
                    sufficient_evidence[field.field_id] = verified
            else:
                reasons[field.field_id] = GapReason(status)
                citations[field.field_id] = verified

    gaps = []
    for field_id, field in candidates.items():
        if field_id not in reasons:
            continue
        evidence = [item for mapped in field.facts for item in mapped.fact.evidence]
        evidence.extend(item.evidence for item in field.answers)
        evidence.extend(citations.get(field_id, []))
        terminal_answer = terminal.get(field_id)
        if terminal_answer:
            evidence.append(terminal_answer.evidence)
        by_source = {(item.chat_id, item.message_id, item.quote): item for item in evidence}
        gaps.append(Gap(
            field_id=field_id, reason=reasons[field_id], current_evidence=list(by_source.values()),
            terminal_answer_status=terminal_answer.answer.status if terminal_answer else None,
        ))
    return gaps
