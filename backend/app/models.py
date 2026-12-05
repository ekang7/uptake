"""Shared contracts (SPEC §2-§5). Shapes only: grounding and evidence rules live in validators."""
import hashlib
import re
import unicodedata
import uuid
from datetime import date, datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import (
    BaseModel, ConfigDict, Field, StrictBool, StrictInt, StringConstraints, model_validator,
)


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- Message ids and quote checks ---
# ChatGPT message id = node id; Claude = message uuid.

def paste_message_id(text: str, index: int) -> str:
    """`text` is the whole pasted text; `index` is the message's position in it."""
    return f"paste-{hashlib.sha1(text.encode()).hexdigest()[:12]}-{index}"


def portal_message_id() -> str:
    return str(uuid.uuid4())


def _normalize(s: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", s))


def quote_in(text: str, quote: str) -> bool:
    """The one evidence check: exact substring after NFC and whitespace collapsing."""
    needle = _normalize(quote)
    return bool(needle.strip()) and needle in _normalize(text)


# --- Shared vocabularies ---

Source = Literal["chatgpt", "claude", "paste", "portal"]
Category = Literal[
    "symptom", "condition", "medication", "supplement", "allergy", "procedure",
    "family_history", "social_history", "self_reported_measurement",
    "patient_question", "provider_preference", "goal", "exposure", "reported_result",
]
Subject = Annotated[str, StringConstraints(pattern=r"^(self|other|hypothetical|family:.+)$")]
AssertedBy = Literal["patient", "ai_suggestion", "clinician_reported"]
GapReason = Literal["missing", "vague", "contradictory"]
TerminalAnswer = Literal["prefer_not_to_say", "dont_know", "not_applicable"]
QuestionKind = Literal["form_filling", "history_update", "context_enriching"]
AnswerType = Literal["scale", "yes_no", "choice", "date", "free_text"]
NONE_OF_THESE = "None of these"
Priority = Annotated[int, Field(ge=1, le=5)]


class SessionState(StrEnum):
    INGESTED = "INGESTED"
    SELECTED = "SELECTED"
    EXTRACTED = "EXTRACTED"
    CHECKED = "CHECKED"
    QUESTIONING = "QUESTIONING"
    ANSWERED = "ANSWERED"
    COMPLETE = "COMPLETE"
    RENDERED = "RENDERED"


# --- SPEC §3 types ---

class SourceMessage(Model):
    id: str
    source: Source
    chat_id: str
    chat_title: str
    role: Literal["user", "assistant"]
    timestamp: datetime | None
    text: str


class Evidence(Model):
    chat_id: str
    message_id: str
    quote: str = Field(min_length=1)


class NormalizedCode(Model):
    system: Literal["SNOMED", "ICD10CM", "RxNorm"]
    code: str
    display: str


class Attributes(Model):
    model_config = ConfigDict(extra="allow")  # SPEC's list is open-ended

    onset: str | None = None
    location: str | None = None
    duration: str | None = None
    character: str | None = None
    aggravating: str | None = None
    relieving: str | None = None
    timing: str | None = None
    severity_0_10: int | None = Field(None, ge=0, le=10)
    value: str | None = None  # measurements, results, doses


class ClinicalFact(Model):
    id: str
    category: Category
    name: str
    normalized_code: NormalizedCode | None = None
    attributes: Attributes = Field(default_factory=Attributes)
    negated: bool  # required: an omission must not read as a positive finding
    subject: Subject
    asserted_by: AssertedBy
    certainty: Literal["confirmed", "suspected", "unsure"]
    observed_at: date | None = None  # when it happened
    reported_at: datetime | None = None  # when they said it; None for undated pastes
    evidence: list[Evidence] = Field(min_length=1)
    field_ids: list[str] = []
    superseded_by: str | None = None


class Contradiction(Model):
    """Feeds a Gap with reason=contradictory for each of its field_ids."""
    fact_ids: list[str] = Field(min_length=2)
    field_ids: list[str]
    description: str


class Gap(Model):
    field_id: str
    reason: GapReason
    current_evidence: list[Evidence] = []


class PatientTranscriptSnippet(Model):
    quote: str = Field(min_length=1)
    message_id: str


class ExternalSourceSnippet(Model):
    quote: str = Field(min_length=1)
    source_url: str


class FieldInput(Model):
    """How the patient answers one intake form field (SPEC §3[D])."""
    answer_types: list[AnswerType]
    choices: list[str] = []  # a checklist: the patient ticks any that apply


class FollowUpQuestion(Model):
    id: str
    kind: QuestionKind
    text: str
    answer_type: AnswerType
    choices: list[str] | None = None
    # Left out when false, so recorded inputs that carry questions keep their replay keys.
    multiple: bool = Field(default=False, exclude_if=lambda multiple: not multiple)
    target_field_ids: list[str] = []
    clinical_rationale: str  # provider-only
    evidence_snippets: list[tuple[PatientTranscriptSnippet, ExternalSourceSnippet]] = []
    # Preserve serialized inputs (and replay keys) for questions without history evidence.
    history_evidence: list[PatientTranscriptSnippet] = Field(default_factory=list, exclude_if=lambda evidence: not evidence)
    sources: list[str] = []
    priority: Priority  # 1 = highest


class AnswerSubmission(Model):
    """Exactly one of `value` or `terminal`."""
    question_id: str
    value: StrictBool | StrictInt | str | list[str] | None = None
    terminal: TerminalAnswer | None = None

    @model_validator(mode="after")
    def _one_of(self):
        if (self.value is None) == (self.terminal is None):
            raise ValueError("set exactly one of value, terminal")
        return self


class Answer(AnswerSubmission):
    field_ids: list[str]  # the question's target_field_ids
    message_id: str  # portal SourceMessage carrying the answer


class CitedSentence(Model):
    text: str
    fact_ids: list[str] = Field(min_length=1)


class SummaryField(Model):
    field_id: str
    sentences: list[CitedSentence]


class ChatRef(Model):
    source: Source
    chat_id: str
    chat_title: str


class Provenance(Model):
    chats: list[ChatRef]
    date_from: datetime | None = None
    date_to: datetime | None = None


class SummarizerOut(Model):
    """Both lists are in intake-form order. O, A, P and clinician_only fields have no content."""
    subjective: list[SummaryField]  # chief_complaint, subjective, review_of_systems
    patient_notes: list[SummaryField]  # patient_notes.*


class Summary(SummarizerOut):
    open_gaps: list[Gap]
    contradictions: list[Contradiction]
    provenance: Provenance


class TimelineRow(Model):
    date: date | None
    symptom: str
    attribute: str
    value: str
    severity: int | None = Field(None, ge=0, le=10)
    chat_id: str
    message_id: str
    fact_id: str


# --- Web allowlist (SPEC §3[E]); a domain covers its subdomains ---

ALLOWLIST = (
    "nih.gov", "cdc.gov", "nhs.uk", "mayoclinic.org", "clevelandclinic.org",
    "jamanetwork.com", "aad.org",
)


class FetchedPage(Model):
    url: str
    text: str
    fetched_at: datetime


# --- Agent In/Out ---

class RelevanceIn(Model):
    chat_id: str
    chat_title: str
    messages: list[SourceMessage]


class RelevanceOut(Model):
    health_relevant: bool


class ExtractorIn(Model):
    """Incremental mode: `messages` are only the new ones."""
    messages: list[SourceMessage]
    existing_facts: list[ClinicalFact] = []


class ExtractorOut(Model):
    facts: list[ClinicalFact]


class ReconcilerIn(Model):
    facts: list[ClinicalFact]


class ReconcilerOut(Model):
    facts: list[ClinicalFact]
    contradictions: list[Contradiction]


class CompletenessIn(Model):
    facts: list[ClinicalFact]
    answers: list[Answer] = []
    contradictions: list[Contradiction] = []


class CompletenessOut(Model):
    gaps: list[Gap]


class QuestionGenIn(Model):
    gaps: list[Gap]
    facts: list[ClinicalFact]
    chief_complaint: str
    messages: list[SourceMessage] = []  # for patient quotes
    asked: list[FollowUpQuestion] = []
    answers: list[Answer] = []
    form_slots: int = Field(default=2, ge=0)
    extra_slots: int = Field(default=1, ge=0)
    field_inputs: dict[str, FieldInput] = {}  # per open gap, from the intake form


class QuestionGenOut(Model):
    questions: list[FollowUpQuestion]

class SummarizerIn(Model):
    facts: list[ClinicalFact]


class SimulatedPatientIn(Model):
    record: str  # hidden ground-truth record
    questions: list[FollowUpQuestion]


class SimulatedPatientOut(Model):
    answers: list[AnswerSubmission]


# --- API requests/responses ---

class UploadRequest(Model):
    """chatgpt/claude send the export as a multipart file part alongside these fields."""
    source: Literal["chatgpt", "claude", "paste"]
    pasted_text: str | None = None
    pasted_date: date | None = None


class SessionStatus(Model):
    """Response to upload, set selection and post answers."""
    session_id: str
    state: SessionState


class ConversationInfo(Model):
    chat_id: str
    chat_title: str
    source: Source
    health_relevant: bool
    selected: bool
    message_count: int
    first_at: datetime | None = None
    last_at: datetime | None = None


class ConversationList(Model):
    session_id: str
    conversations: list[ConversationInfo]


class SetSelectionRequest(Model):
    chat_ids: list[str]


class SummaryResponse(Model):
    session_id: str
    summary: Summary
    facts: list[ClinicalFact]  # resolves sentence fact_ids to source quotes


class TimelineResponse(Model):
    session_id: str
    rows: list[TimelineRow]


class PatientQuestion(Model):
    """FollowUpQuestion without the provider-only parts."""
    id: str
    kind: QuestionKind
    text: str
    answer_type: AnswerType
    choices: list[str] | None = None
    multiple: bool = Field(default=False, exclude_if=lambda multiple: not multiple)  # as in FollowUpQuestion
    priority: Priority


class QuestionTurn(Model):
    question: str
    answer: AnswerSubmission


class QuestionBatch(Model):
    session_id: str
    state: SessionState
    round: int
    working: bool = False
    remaining_in_batch: int = 0
    history: list[QuestionTurn] = []
    # Existing sessions can still have an open batch of five.
    questions: list[PatientQuestion] = Field(max_length=5)


class PostAnswersRequest(Model):
    answers: list[AnswerSubmission] = Field(max_length=5)


class ProviderSessionView(Model):
    session_id: str
    state: SessionState
    summary: Summary | None = None  # None until rendered
    facts: list[ClinicalFact]
    timeline: list[TimelineRow]
    messages: list[SourceMessage]
    questions: list[FollowUpQuestion]
    answers: list[Answer]


# --- Evaluation ---

class GroundTruthFact(Model):
    source: Source
    chat_id: str
    message_id: str
    quote: str
    category: Category
    name: str
    subject: Subject
    asserted_by: AssertedBy
    negated: bool
    field_ids: list[str]


class ExpectedGap(Model):
    field_id: str
    reason: GapReason


class GroundTruth(Model):
    """fixtures/patients/*/labels.json"""
    facts: list[GroundTruthFact]
    expected_gaps: list[ExpectedGap]
    non_health_chat_ids: list[str]
    injection_message_ids: list[str]


class Scorecard(Model):
    timestamp: datetime
    git_sha: str
    metrics: dict[str, float]
    per_patient: dict
