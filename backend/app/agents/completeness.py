"""Find open intake fields while retaining the evidence that informs each gap."""

from collections import defaultdict
from pathlib import Path
from typing import Literal

from pydantic import Field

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


class CompletenessInput(Contract):
    facts: list[ClinicalFact]
    contradictions: list[tuple[FactId, FactId]] = Field(default_factory=list)
    questions: list[FollowUpQuestion] = Field(default_factory=list)
    answers: list[Answer] = Field(default_factory=list)
    messages: list[SourceMessage] = Field(default_factory=list)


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


class FieldVerdict(Contract):
    field_id: FieldId
    status: Literal["sufficient", "vague", "contradictory"]


class SpecificityResult(Contract):
    fields: list[FieldVerdict]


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
    max_output_tokens: int = 4096,
) -> list[Gap]:
    """Check grounded facts and follow-up answers. Gap IDs are the form's field IDs."""
    form = load_intake_form(form_path)
    mapping = load_fact_field_map(form, map_path)
    targets = form.target_fields
    candidates = {
        field_id: FieldCandidates(field_id=field_id, facts=[], answers=[])
        for field_id in targets
    }
    for fact in input.facts:
        if fact.asserted_by == AssertedBy.AI_SUGGESTION:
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
    terminal = set()
    for answer in input.answers:
        question = questions.get(answer.question_id)
        if question is None:
            raise ValueError("Answer must reference a known question")
        if question.kind != QuestionKind.FORM_FILLING:
            continue
        matches = messages[answer.message_id]
        if len(matches) != 1 or matches[0].role != Role.USER:
            raise ValueError("Form answer must reference one patient message")
        message = matches[0]
        evidence = FactEvidence(chat_id=message.chat_id, message_id=message.id, quote=message.text)
        for field_id in dict.fromkeys(question.target_field_ids):
            if field_id not in targets:
                continue
            if answer.status != AnswerStatus.ANSWERED:
                terminal.add(field_id)
            else:
                candidates[field_id].answers.append(FieldAnswer(answer=answer, evidence=evidence))

    reasons: dict[str, GapReason] = {}
    pending = []
    for field_id, field in candidates.items():
        if field_id in terminal:
            continue
        ids = {item.fact.id for item in field.facts}
        if any(left != right and left in ids and right in ids for left, right in input.contradictions):
            reasons[field_id] = GapReason.CONTRADICTORY
        elif field.facts or field.answers:
            pending.append(field)
        else:
            reasons[field_id] = GapReason.MISSING

    if pending:
        result = llm.complete(
            "completeness", SpecificityInput(fields=pending), SpecificityResult,
            settings=settings, replay=replay, record=record, synthetic=synthetic,
            budget=budget, max_input_tokens=max_input_tokens, max_output_tokens=max_output_tokens,
        )
        statuses = {field.field_id: field.status for field in result.fields}
        if len(statuses) != len(result.fields) or statuses.keys() != {field.field_id for field in pending}:
            raise llm.CompletionError("Specificity result must cover each submitted field exactly once")
        reasons.update({
            field_id: GapReason(status) for field_id, status in statuses.items() if status != "sufficient"
        })

    gaps = []
    for field_id, field in candidates.items():
        if field_id not in reasons:
            continue
        evidence = [item for mapped in field.facts for item in mapped.fact.evidence]
        evidence.extend(item.evidence for item in field.answers)
        by_source = {(item.chat_id, item.message_id, item.quote): item for item in evidence}
        gaps.append(Gap(field_id=field_id, reason=reasons[field_id], current_evidence=list(by_source.values())))
    return gaps
