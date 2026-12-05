// Hand-written mirror of the API models in backend/app/models.py. Datetimes and dates are ISO strings.

export type Source = "chatgpt" | "claude" | "paste" | "portal";
export type Category =
  | "symptom" | "condition" | "medication" | "supplement" | "allergy" | "procedure"
  | "family_history" | "social_history" | "self_reported_measurement"
  | "patient_question" | "provider_preference" | "goal" | "exposure" | "reported_result";
export type AssertedBy = "patient" | "ai_suggestion" | "clinician_reported";
export type GapReason = "missing" | "vague" | "contradictory";
export type TerminalAnswer = "prefer_not_to_say" | "dont_know" | "not_applicable";
export type QuestionKind = "form_filling" | "context_enriching";
export type AnswerType = "scale" | "yes_no" | "choice" | "date" | "free_text";
export type SessionState =
  | "INGESTED" | "SCREENED" | "EXTRACTED" | "CHECKED" | "QUESTIONING"
  | "ANSWERED" | "COMPLETE" | "RENDERED" | "ESCALATED";

export interface SourceMessage {
  id: string;
  source: Source;
  chat_id: string;
  chat_title: string;
  role: "user" | "assistant";
  timestamp: string | null;
  text: string;
}
export interface Evidence { chat_id: string; message_id: string; quote: string }
export interface NormalizedCode { system: "SNOMED" | "ICD10CM" | "RxNorm"; code: string; display: string }
export interface Attributes {
  onset?: string | null;
  location?: string | null;
  duration?: string | null;
  character?: string | null;
  aggravating?: string | null;
  relieving?: string | null;
  timing?: string | null;
  severity_0_10?: number | null;
  value?: string | null;
  [key: string]: unknown;
}
export interface ClinicalFact {
  id: string;
  category: Category;
  name: string;
  normalized_code?: NormalizedCode | null;
  attributes: Attributes;
  negated: boolean;
  subject: string; // self | other | hypothetical | family:<relation>
  asserted_by: AssertedBy;
  certainty: "confirmed" | "suspected" | "unsure";
  observed_at?: string | null;
  reported_at?: string | null;
  evidence: Evidence[];
  field_ids: string[];
  superseded_by?: string | null;
}
export interface Contradiction { fact_ids: string[]; field_ids: string[]; description: string }
export interface Gap { field_id: string; reason: GapReason; current_evidence: Evidence[] }
export interface FollowUpQuestion {
  id: string;
  kind: QuestionKind;
  text: string;
  answer_type: AnswerType;
  choices?: string[] | null;
  target_field_ids: string[];
  clinical_rationale: string;
  evidence_snippets: [{ quote: string; message_id: string }, { quote: string; source_url: string }][];
  sources: string[];
  priority: number;
}
export type PatientQuestion = Pick<FollowUpQuestion, "id" | "kind" | "text" | "answer_type" | "choices" | "priority">;
export type AnswerValue = boolean | number | string | string[];
// Exactly one of value, terminal.
export type AnswerSubmission =
  | { question_id: string; value: AnswerValue; terminal?: null }
  | { question_id: string; terminal: TerminalAnswer; value?: null };
export type Answer = AnswerSubmission & { field_ids: string[]; message_id: string };
export interface RedFlagResult {
  flag_class: "emergency" | "historical" | "none";
  matched_rule?: string | null;
  message_id: string;
}
export interface CitedSentence { text: string; fact_ids: string[] }
export interface SummaryField { field_id: string; sentences: CitedSentence[] }
export interface ChatRef { source: Source; chat_id: string; chat_title: string }
export interface Provenance { chats: ChatRef[]; date_from?: string | null; date_to?: string | null }
export interface Summary {
  subjective: SummaryField[];
  patient_notes: SummaryField[];
  open_gaps: Gap[];
  contradictions: Contradiction[];
  red_flags: RedFlagResult[];
  provenance: Provenance;
}
export interface TimelineRow {
  date: string | null;
  symptom: string;
  attribute: string;
  value: string;
  severity?: number | null;
  chat_id: string;
  message_id: string;
  fact_id: string;
}

// API requests/responses

export interface UploadRequest {
  source: "chatgpt" | "claude" | "paste";
  pasted_text?: string | null;
  pasted_date?: string | null;
}
export interface EscalationState { escalated: boolean; message?: string | null; red_flags: RedFlagResult[] }
export interface SessionStatus { session_id: string; state: SessionState; escalation: EscalationState }
export interface ConversationInfo {
  chat_id: string;
  chat_title: string;
  source: Source;
  health_relevant: boolean;
  selected: boolean;
  message_count: number;
  first_at?: string | null;
  last_at?: string | null;
}
export interface ConversationList { session_id: string; conversations: ConversationInfo[] }
export interface SetSelectionRequest { chat_ids: string[] }
export interface SummaryResponse { session_id: string; summary: Summary; facts: ClinicalFact[] }
export interface TimelineResponse { session_id: string; rows: TimelineRow[] }
export interface QuestionBatch {
  session_id: string;
  state: SessionState;
  round: number;
  questions: PatientQuestion[];
  escalation: EscalationState;
}
export interface PostAnswersRequest { answers: AnswerSubmission[] }
export interface ProviderSessionView {
  session_id: string;
  state: SessionState;
  summary?: Summary | null;
  facts: ClinicalFact[];
  timeline: TimelineRow[];
  messages: SourceMessage[];
  questions: FollowUpQuestion[];
  answers: Answer[];
  escalation: EscalationState;
}
