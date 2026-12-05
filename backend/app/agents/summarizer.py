"""Build the intake output from verified, attributed transcript evidence."""

from collections import Counter, defaultdict
from pathlib import Path

from pydantic import Field, StrictInt

from app import llm
from app.config import Settings
from app.intake_form import IntakeForm, load_intake_form
from app.models import (
    AssertedBy,
    ChatProvenance,
    CitedStatement,
    ClinicalFact,
    ClinicianSlot,
    Contract,
    FactCategory,
    FactEvidence,
    FactId,
    FieldId,
    Gap,
    Role,
    SafetyFlag,
    SourceMessage,
    Summary,
    SummaryField,
    SummarySafetyFlag,
    TimelineRow,
)
from app.outputs import FactSource, IntakeOutput, PatientView

CHIEF = "chief_complaint"
FAMILY_HISTORY = "subjective.treatment_and_background.family_history"
HPI = "subjective.presenting_concern.history_of_present_illness"
ROS = "review_of_systems"
SOAP_SUBJECTIVE = {CHIEF, "subjective", ROS}
SOAP_CLINICIAN = {"objective", "assessment", "plan", "o", "a", "p"}
NOTES = "patient_notes."
QUESTIONS = "patient_questions_and_goals"
READINGS = "patient_reported_measurements_and_results"
SUGGESTIONS = "conditions_researched_or_ai_suggested"
NOTE_LABELS = {
    QUESTIONS: "Patient question or goal",
    READINGS: "Patient-reported measurement or result",
    SUGGESTIONS: "AI-suggested condition",
}


class SummarizationInput(Contract):
    facts: list[ClinicalFact]
    messages: list[SourceMessage]
    contradictions: list[tuple[FactId, FactId]] = Field(default_factory=list)
    open_gaps: list[Gap] = Field(default_factory=list)
    red_flags: list[SafetyFlag] = Field(default_factory=list)


class SummarySelection(Contract):
    field_id: FieldId
    fact_id: FactId
    evidence: FactEvidence


class SummarySelections(Contract):
    selections: list[SummarySelection]


class SummaryPromptInput(Contract):
    fields: list[FieldId]
    facts: list[ClinicalFact]


class IndexedQuote(Contract):
    index: int
    quote: str


class IndexedSummaryFact(ClinicalFact):
    evidence: list[IndexedQuote]


class IndexedSummaryInput(Contract):
    fields: dict[str, FieldId]
    facts: list[IndexedSummaryFact]


class IndexedSelections(Contract):
    fields: dict[str, dict[str, StrictInt]]


class SummaryReference(Contract):
    field: StrictInt
    evidence: StrictInt


class SummaryReferences(Contract):
    selections: list[SummaryReference]


def _eligible_for_section(fact: ClinicalFact, section: str) -> bool:
    if section == CHIEF:
        return (not fact.negated and fact.asserted_by == AssertedBy.PATIENT
                and fact.category in {FactCategory.SYMPTOM, FactCategory.CONDITION})
    return section != ROS or fact.category == FactCategory.SYMPTOM


def _select_quotes(request: SummaryPromptInput, *, replay: Path | None, **options) -> list[SummarySelection]:
    if replay is not None and llm.has_replay_fixture("summarization", request, SummarySelections, replay):
        return llm.complete("summarization", request, SummarySelections, replay=replay, **options).selections

    sources = []
    indexed_facts = []
    for fact in request.facts:
        quotes = []
        for evidence in fact.evidence:
            quotes.append(IndexedQuote(index=len(sources), quote=evidence.quote))
            sources.append((fact, evidence))
        indexed_facts.append(IndexedSummaryFact(
            **fact.model_dump(exclude={"id", "evidence"}), id=str(len(indexed_facts)), evidence=quotes,
        ))

    sections = {field.split(".")[0] for field in request.fields}
    allowed = {section for section in sections if any(_eligible_for_section(fact, section) for fact in request.facts)}
    fields = {str(index): field for index, field in enumerate(request.fields) if field.split(".")[0] in allowed}
    if not fields:
        return []
    wire = IndexedSummaryInput(fields=fields, facts=indexed_facts)
    limits = {key: (8 if field == HPI else 1 if field.split(".")[0] == CHIEF else 3) for key, field in fields.items()}
    if replay is not None and llm.has_replay_fixture(
        "summarization", wire, IndexedSelections, replay, prompt_name="summarizer_refs",
    ):
        original = llm.complete("summarization", wire, IndexedSelections, replay=replay,
                                prompt_name="summarizer_refs", **options)
        refs = [(key, values.get(str(slot), -1)) for key, values in original.fields.items()
                for slot in range(limits.get(key, 0))]
    else:
        result = llm.complete("summarization", wire, SummaryReferences, replay=replay,
                              prompt_name="summarizer_pairs", strict_tool=True, **options)
        refs = [(str(item.field), item.evidence) for item in result.selections]

    selections = []
    chosen = defaultdict(set)
    for key, index in refs:
        if key not in fields or not 0 <= index < len(sources):
            continue
        fact, evidence = sources[index]
        field_id = fields[key]
        identity = (fact.id, evidence.quote)
        if (not _eligible_for_section(fact, field_id.split(".")[0])
                or identity in chosen[key] or len(chosen[key]) >= limits[key]):
            continue
        chosen[key].add(identity)
        selections.append(SummarySelection(field_id=field_id, fact_id=fact.id, evidence=evidence))
    return selections


def _note(fact: ClinicalFact) -> str | None:
    if fact.asserted_by == AssertedBy.AI_SUGGESTION:
        return SUGGESTIONS if fact.category == FactCategory.CONDITION else None
    if fact.category in {FactCategory.SELF_REPORTED_MEASUREMENT, FactCategory.REPORTED_RESULT}:
        return READINGS
    if fact.asserted_by == AssertedBy.PATIENT and fact.category in {
        FactCategory.PATIENT_QUESTION, FactCategory.GOAL, FactCategory.PROVIDER_PREFERENCE,
    }:
        return QUESTIONS
    return None


def _statement(fact: ClinicalFact, evidence: FactEvidence, label: str = "Patient reports") -> CitedStatement:
    return CitedStatement(text=f'{label}: “{evidence.quote}”', fact_ids=[fact.id])


def _timeline(facts: list[ClinicalFact]) -> list[TimelineRow]:
    rows = []
    for fact in facts:
        when = fact.observed_at or fact.reported_at
        if fact.category != FactCategory.SYMPTOM or when is None:
            continue
        attributes = fact.attributes.model_dump(exclude_none=True)
        severity = attributes.pop("severity_0_10", None)
        values = {"presence": "Absent" if fact.negated else "Reported present"}
        if not fact.negated:
            values.update({
                key: value for key, value in attributes.items()
                if key != "presence" and isinstance(value, (str, int, float, bool))
            })
        rows.extend(
            TimelineRow(
                date=when.date(), date_kind="observed" if fact.observed_at is not None else "reported",
                symptom=fact.name, attribute=key, value=value,
                severity=severity if key == "presence" and not fact.negated else None,
                source=fact.evidence[0],
            )
            for key, value in values.items()
        )
    return sorted(rows, key=lambda row: row.date)


def run_summarization(
    input: SummarizationInput,
    *,
    form: IntakeForm | None = None,
    settings: Settings | None = None,
    replay: Path | None = None,
    record: Path | None = None,
    synthetic: bool = False,
    budget: llm.Budget | None = None,
    max_input_tokens: int | None = None,
    max_output_tokens: int = 4096,
) -> IntakeOutput:
    form = form if form is not None else load_intake_form()
    messages = defaultdict(list)
    chats = defaultdict(list)
    for message in input.messages:
        messages[message.chat_id, message.id].append(message)
        chats[message.chat_id].append(message.timestamp)

    def verified(evidence: FactEvidence, role: Role | None = None) -> bool:
        matches = messages[evidence.chat_id, evidence.message_id]
        return (
            len(matches) == 1
            and (role is None or matches[0].role == role)
            and bool(evidence.quote.strip())
            and evidence.quote in matches[0].text
        )

    ids = Counter(fact.id for fact in input.facts)
    facts = {}
    ambiguous_evidence_fact_count = 0
    for fact in input.facts:
        family_history = (
            fact.category == FactCategory.FAMILY_HISTORY
            and fact.subject.startswith("family:")
            and fact.asserted_by != AssertedBy.AI_SUGGESTION
            and FAMILY_HISTORY in form.target_fields
        )
        if ids[fact.id] != 1 or (not family_history and (
            fact.subject != "self" or fact.category == FactCategory.FAMILY_HISTORY
        )):
            continue
        if any(len(messages[item.chat_id, item.message_id]) > 1 for item in fact.evidence):
            ambiguous_evidence_fact_count += 1
            continue
        role = Role.ASSISTANT if fact.asserted_by == AssertedBy.AI_SUGGESTION else Role.USER
        if all(verified(item, role) for item in fact.evidence):
            facts[fact.id] = fact
    clinical = {
        fact.id: fact for fact in facts.values()
        if fact.subject == "self" and _note(fact) is None and fact.asserted_by != AssertedBy.AI_SUGGESTION
    }
    model_fields = [
        field_id for field_id in form.target_fields
        if field_id.split(".")[0] in SOAP_SUBJECTIVE and field_id != FAMILY_HISTORY
    ]
    content = defaultdict(list)
    seen = set()
    if clinical and model_fields:
        selections = _select_quotes(
            SummaryPromptInput(fields=model_fields, facts=list(clinical.values())),
            settings=settings, replay=replay, record=record, synthetic=synthetic, budget=budget,
            max_input_tokens=max_input_tokens, max_output_tokens=max_output_tokens,
        )
        for selection in selections:
            field_id = selection.field_id
            fact = clinical.get(selection.fact_id)
            section = field_id.split(".")[0]
            if (
                field_id not in model_fields or fact is None or selection.evidence not in fact.evidence
                or not _eligible_for_section(fact, section)
            ):
                continue
            key = (field_id, fact.id, selection.evidence.quote)
            if key in seen or (section == CHIEF and content[field_id]):
                continue
            seen.add(key)
            if section == CHIEF:
                statement = CitedStatement(text=selection.evidence.quote, fact_ids=[fact.id])
            else:
                label = (
                    "Patient recalls a clinician saying"
                    if fact.asserted_by == AssertedBy.CLINICIAN_REPORTED else "Patient reports"
                )
                statement = _statement(fact, selection.evidence, label)
            content[field_id].append(statement)

    for fact in facts.values():
        if fact.subject.startswith("family:"):
            relative = fact.subject.removeprefix("family:")
            label = (
                "Patient recalls a clinician describing"
                if fact.asserted_by == AssertedBy.CLINICIAN_REPORTED else "Patient reports"
            )
            content[FAMILY_HISTORY].append(_statement(fact, fact.evidence[0], f"{label} family history ({relative})"))
            continue
        note = _note(fact)
        if note and NOTES + note in form.target_fields:
            label = "Provider preference" if fact.category == FactCategory.PROVIDER_PREFERENCE else NOTE_LABELS[note]
            content[NOTES + note].append(_statement(fact, fact.evidence[0], label))

    contradictions = []
    seen_pairs = set()
    for left, right in input.contradictions:
        pair = frozenset((left, right))
        if len(pair) != 2 or pair in seen_pairs or not pair <= facts.keys():
            continue
        first, second = facts[left], facts[right]
        note = _note(first)
        if (
            first.category != second.category or first.asserted_by != second.asserted_by
            or (left not in clinical and note != READINGS)
        ):
            continue
        seen_pairs.add(pair)
        contradictions.append(CitedStatement(
            text=(
                f'{NOTE_LABELS[note] if note else "Differing reports"}: '
                f'“{first.evidence[0].quote}” and “{second.evidence[0].quote}”'
            ),
            fact_ids=[left, right],
        ))

    provenance = []
    for chat_id, timestamps in chats.items():
        dated = [timestamp for timestamp in timestamps if timestamp is not None]
        provenance.append(ChatProvenance(
            chat_id=chat_id, first_message_at=min(dated, default=None),
            last_message_at=max(dated, default=None),
        ))

    return IntakeOutput(
        summary=Summary(
            fields=[
                ClinicianSlot(field_id=field_id, content=None)
                if field_id not in form.target_fields or field_id.split(".")[0].lower() in SOAP_CLINICIAN
                else SummaryField(field_id=field_id, content=content[field_id])
                for field_id in form.leaf_fields
            ],
            contradictions=contradictions,
            open_gaps=[
                gap.model_copy(update={"current_evidence": [
                    item for item in gap.current_evidence if verified(item, Role.USER)
                ]})
                for gap in input.open_gaps
                if gap.field_id in form.target_fields
                and gap.field_id.split(".")[0].lower() not in SOAP_CLINICIAN
            ],
            red_flags=[
                SummarySafetyFlag(
                    category=flag.category, status=flag.status,
                    evidence=flag.evidence if verified(flag.evidence, Role.USER) else None,
                )
                for flag in input.red_flags
            ],
            ambiguous_evidence_fact_count=ambiguous_evidence_fact_count,
            provenance=provenance,
        ),
        timeline=_timeline([fact for fact in clinical.values() if fact.asserted_by == AssertedBy.PATIENT]),
        facts=[FactSource(id=fact.id, evidence=fact.evidence) for fact in facts.values()],
        patient_view=PatientView(
            concerns=content[HPI] or [
                statement for field_id in model_fields
                if field_id.split(".")[0] == CHIEF for statement in content[field_id]
            ],
            questions_and_goals=content[NOTES + QUESTIONS],
            patient_reported_measurements_and_results=content[NOTES + READINGS],
            ai_suggestions_and_researched_conditions=content[NOTES + SUGGESTIONS],
        ),
    )
