from datetime import date
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    StrictBool,
    StrictFloat,
    StrictInt,
    StringConstraints,
    model_validator,
)

NonBlank = Annotated[str, StringConstraints(pattern=r"\S")]
ChatId = NonBlank
MessageId = NonBlank
FactId = NonBlank
FieldId = NonBlank
Severity = Annotated[float, Field(strict=True, ge=0, le=10)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Source(StrEnum):
    CHATGPT = "chatgpt"
    CLAUDE = "claude"
    PASTED = "pasted"
    UPTAKE = "uptake"


class Role(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"


class SourceMessage(Contract):
    id: MessageId
    source: Source
    chat_id: ChatId
    chat_title: str
    role: Role
    timestamp: AwareDatetime | None
    text: NonBlank


class PatientTranscriptSnippet(Contract):
    quote: NonBlank
    message_id: MessageId


class FactEvidence(PatientTranscriptSnippet):
    chat_id: ChatId


class FactCategory(StrEnum):
    SYMPTOM = "symptom"
    CONDITION = "condition"
    MEDICATION = "medication"
    SUPPLEMENT = "supplement"
    ALLERGY = "allergy"
    PROCEDURE = "procedure"
    FAMILY_HISTORY = "family_history"
    SOCIAL_HISTORY = "social_history"
    SELF_REPORTED_MEASUREMENT = "self_reported_measurement"
    PATIENT_QUESTION = "patient_question"
    PROVIDER_PREFERENCE = "provider_preference"
    GOAL = "goal"
    EXPOSURE = "exposure"
    REPORTED_RESULT = "reported_result"


class CodeSystem(StrEnum):
    SNOMED = "SNOMED"
    ICD10CM = "ICD10CM"
    RXNORM = "RxNorm"


class NormalizedCode(Contract):
    system: CodeSystem
    code: NonBlank
    display: NonBlank


class FactAttributes(Contract):
    # Reconciled facts can carry category-specific attributes alongside OLDCARTS.
    model_config = ConfigDict(extra="allow")

    onset: str | None = None
    location: str | None = None
    duration: str | None = None
    character: str | None = None
    aggravating: str | None = None
    relieving: str | None = None
    timing: str | None = None
    severity_0_10: Severity | None = None


FactSubject = Annotated[
    str, StringConstraints(pattern=r"^(self|other|hypothetical|family:[^\s:]+([ -][^\s:]+)*)$")
]


class AssertedBy(StrEnum):
    PATIENT = "patient"
    AI_SUGGESTION = "ai_suggestion"
    CLINICIAN_REPORTED = "clinician_reported"


class Certainty(StrEnum):
    CONFIRMED = "confirmed"
    SUSPECTED = "suspected"
    UNSURE = "unsure"


class ClinicalFact(Contract):
    id: FactId
    category: FactCategory
    name: NonBlank
    normalized_code: NormalizedCode | None = None
    attributes: FactAttributes
    negated: StrictBool
    subject: FactSubject
    asserted_by: AssertedBy
    certainty: Certainty
    observed_at: AwareDatetime | None = None
    reported_at: AwareDatetime | None
    evidence: Annotated[list[FactEvidence], Field(min_length=1)]


class RedFlagCategory(StrEnum):
    CHEST_PAIN = "chest_pain"
    STROKE = "stroke"
    SUICIDAL_IDEATION = "suicidal_ideation"
    SEVERE_ALLERGIC_REACTION = "severe_allergic_reaction"
    PHYSICAL_EMERGENCY = "physical_emergency"


class SafetyStatus(StrEnum):
    CLEAR = "clear"
    HISTORICAL = "historical"
    ESCALATED = "escalated"


class SafetyFlag(Contract):
    category: RedFlagCategory
    status: Literal[SafetyStatus.HISTORICAL, SafetyStatus.ESCALATED]
    evidence: FactEvidence


class SafetyResult(Contract):
    flags: list[SafetyFlag] = Field(default_factory=list)

    @property
    def status(self) -> SafetyStatus:
        if any(flag.status == SafetyStatus.ESCALATED for flag in self.flags):
            return SafetyStatus.ESCALATED
        return SafetyStatus.HISTORICAL if self.flags else SafetyStatus.CLEAR


class GapReason(StrEnum):
    MISSING = "missing"
    VAGUE = "vague"
    CONTRADICTORY = "contradictory"


class AnswerStatus(StrEnum):
    ANSWERED = "answered"
    PREFER_NOT_TO_SAY = "prefer_not_to_say"
    DONT_KNOW = "dont_know"
    NOT_APPLICABLE = "not_applicable"


class Gap(Contract):
    field_id: FieldId
    reason: GapReason
    current_evidence: list[FactEvidence]
    terminal_answer_status: Literal[
        AnswerStatus.PREFER_NOT_TO_SAY, AnswerStatus.DONT_KNOW, AnswerStatus.NOT_APPLICABLE
    ] | None = None


class ExternalSourceSnippet(Contract):
    quote: NonBlank
    source_url: HttpUrl


class QuestionKind(StrEnum):
    FORM_FILLING = "form_filling"
    CONTEXT_ENRICHING = "context_enriching"


class AnswerType(StrEnum):
    SCALE = "scale"
    YES_NO = "yes_no"
    CHOICE = "choice"
    DATE = "date"
    FREE_TEXT = "free_text"


class FollowUpQuestion(Contract):
    id: NonBlank
    kind: QuestionKind
    text: NonBlank
    answer_type: AnswerType
    choices: list[NonBlank] | None = None
    # The grounding validator checks these lists by kind so candidates remain scorable.
    target_field_ids: list[FieldId]
    clinical_rationale: NonBlank
    evidence_snippets: list[tuple[PatientTranscriptSnippet, ExternalSourceSnippet]]
    sources: list[HttpUrl]
    priority: Annotated[int, Field(strict=True, ge=1, le=5)]

    @model_validator(mode="after")
    def validate_choices(self) -> Self:
        if self.answer_type == AnswerType.CHOICE:
            choices = {choice.strip().casefold() for choice in self.choices or []}
            if len(choices) < 2 or len(choices) != len(self.choices or []):
                raise ValueError("Choice questions require at least two distinct choices")
        elif self.choices is not None:
            raise ValueError("Only choice questions accept choices")
        return self


# Omit the default so historical intake snapshots retain their model replay keys.
OwnWords = Annotated[StrictBool, Field(exclude_if=lambda enabled: not enabled)]


class Answer(Contract):
    question_id: NonBlank
    message_id: MessageId
    own_words: OwnWords = False
    status: AnswerStatus = AnswerStatus.ANSWERED
    value: StrictBool | StrictInt | StrictFloat | NonBlank | None = Field(
        default=None, description="A date answer uses an ISO 8601 calendar date string."
    )

    @model_validator(mode="after")
    def validate_value(self) -> Self:
        if (self.status == AnswerStatus.ANSWERED) != (self.value is not None):
            raise ValueError("value must be present exactly when status is answered")
        return self


class CitedStatement(Contract):
    text: NonBlank
    fact_ids: Annotated[list[FactId], Field(min_length=1)]


class SummaryField(Contract):
    field_id: FieldId
    content: list[CitedStatement]


class ClinicianSlot(Contract):
    field_id: FieldId
    content: None


class ChatProvenance(Contract):
    chat_id: ChatId
    first_message_at: AwareDatetime | None
    last_message_at: AwareDatetime | None


class SummarySafetyFlag(Contract):
    category: RedFlagCategory
    status: Literal[SafetyStatus.HISTORICAL, SafetyStatus.ESCALATED]
    evidence: FactEvidence | None


class Summary(Contract):
    fields: list[SummaryField | ClinicianSlot]
    open_gaps: list[Gap]
    contradictions: list[CitedStatement]
    red_flags: list[SummarySafetyFlag]
    provenance: list[ChatProvenance]
    ambiguous_evidence_fact_count: Annotated[int, Field(ge=0)] = 0


class TimelineRow(Contract):
    date: date
    date_kind: Literal["observed", "reported"] | None = None
    symptom: NonBlank
    attribute: NonBlank
    value: str | float | bool
    severity: Severity | None = None
    source: FactEvidence


class SessionState(StrEnum):
    INGESTED = "INGESTED"
    SCREENED = "SCREENED"
    EXTRACTED = "EXTRACTED"
    CHECKED = "CHECKED"
    QUESTIONING = "QUESTIONING"
    ANSWERED = "ANSWERED"
    COMPLETE = "COMPLETE"
    RENDERED = "RENDERED"
    ESCALATED = "ESCALATED"
