// Output fields mirror backend/app/models.py. The enclosing response and the
// request routes are the integration boundary for D1A.
export type FactEvidence = { chat_id: string; message_id: string; quote: string };
type CitedStatement = { text: string; fact_ids: string[] };
export type PatientView = {
  concerns: CitedStatement[];
  questions_and_goals: CitedStatement[];
  patient_reported_measurements_and_results: CitedStatement[];
  ai_suggestions_and_researched_conditions: CitedStatement[];
};
type Summary = {
  fields: { field_id: string; content: CitedStatement[] | null }[];
  open_gaps: {
    field_id: string;
    reason: "missing" | "vague" | "contradictory";
    current_evidence: FactEvidence[];
    terminal_answer_status?: SkipStatus | null;
  }[];
  contradictions: CitedStatement[];
  ambiguous_evidence_fact_count?: number;
  red_flags: {
    category: "chest_pain" | "stroke" | "suicidal_ideation" | "severe_allergic_reaction" | "physical_emergency";
    status: "historical" | "escalated";
    evidence: FactEvidence | null;
  }[];
  provenance: {
    chat_id: string;
    first_message_at: string | null;
    last_message_at: string | null;
  }[];
};

export type TimelineRow = {
  date: string;
  date_kind?: "observed" | "reported" | null;
  symptom: string;
  attribute: string;
  value: string | number | boolean;
  severity?: number | null;
  source: FactEvidence;
};

export type IntakeOutput = {
  summary: Summary;
  timeline: TimelineRow[];
  facts: { id: string; evidence: FactEvidence[] }[];
};

export type Escalated = { status: "escalated"; escalation: string[] };

export function exportUrl(sessionId: string, format: "pdf" | "json") {
  return `/api/intake/${encodeURIComponent(sessionId)}/exports/${format}`;
}

export type Review = {
  session_id: string;
  conversations: { chat_id: string; chat_title: string; relevant: boolean }[];
};

async function request(path: string, options: RequestInit = {}) {
  const headers = new Headers(options.headers);
  if (options.method === "POST") headers.set("X-Uptake-Request", "1");
  const response = await fetch(path, { ...options, headers, cache: "no-store" });
  if (!response.ok) throw new Error(String(response.status));
  return response;
}

export async function currentAccount(): Promise<{ provider: boolean }> {
  return (await request("/api/auth/me")).json();
}

export async function signIn(data: FormData) {
  await request("/api/auth/sign-in", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email: data.get("email"), password: data.get("password") }),
  });
  return currentAccount();
}

export async function signOut() {
  await request("/api/auth/sign-out", { method: "POST" });
}

export async function claimIntake(id: string) {
  await request(`/api/intake/${encodeURIComponent(id)}/claim`, { method: "POST" });
}

export async function reviewIntake(input: FormData): Promise<Review> {
  const file = input.get("file");
  const upload = file instanceof File;
  const response = await request("/api/intake", {
    method: "POST",
    headers: { "Content-Type": upload ? "application/octet-stream" : "application/json" },
    body: upload ? file : JSON.stringify({ text: input.get("text"), date: input.get("date") || null }),
  });
  return response.json();
}

export function generateOutputs(sessionId: string, chatIds: string[]) {
  return sessionRequest<IntakeOutput | Escalated>(sessionId, "outputs", "POST", { chat_ids: chatIds });
}

export type SkipStatus = "dont_know" | "prefer_not_to_say" | "not_applicable";
export type Question = {
  id: string;
  text: string;
  answer_type: "scale" | "choice" | "yes_no" | "date" | "free_text";
  choices: string[] | null;
};
export type PatientState = {
  state: "QUESTIONING" | "RENDERED" | "ESCALATED";
  round: number;
  questions: Question[];
  answer_options: Partial<Record<SkipStatus, string>>;
  escalation: string[];
  result: PatientView | null;
};
export type Answer = { question_id: string } & (
  { status: "answered"; value: string | number | boolean; own_words?: false } |
  { status: "answered"; value: string; own_words: true } | { status: SkipStatus }
);
type Approval = { approved_at: string | null };

async function sessionRequest<T>(id: string, resource: string, method = "GET", data?: object): Promise<T> {
  const response = await request(`/api/intake/${encodeURIComponent(id)}/${resource}`, {
    method,
    ...(data && { headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) }),
  });
  return response.json();
}

export function startChat(id: string, chatIds: string[]) {
  return sessionRequest<PatientState>(id, "state", "POST", { chat_ids: chatIds });
}

export async function sendAnswers(id: string, round: number, answers: Answer[]) {
  try {
    return await sessionRequest<PatientState>(id, "answers", "POST", { round, answers });
  } catch (error) {
    if (!(error instanceof Error) || error.message !== "409") throw error;
    const state = await sessionRequest<PatientState>(id, "state");
    if (state.state === "QUESTIONING" && state.round === round) throw error;
    return state;
  }
}

export function readOutputs(id: string) {
  return sessionRequest<IntakeOutput | Escalated>(id, "outputs");
}

export function readApproval(id: string) {
  return sessionRequest<Approval>(id, "approval");
}

export function approveSummary(id: string) {
  return sessionRequest<Approval>(id, "approval", "POST");
}
