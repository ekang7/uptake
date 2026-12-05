// Output fields mirror backend/app/models.py. The enclosing response and the
// request routes are the integration boundary for D1A.
export type FactEvidence = { chat_id: string; message_id: string; quote: string };
type CitedStatement = { text: string; fact_ids: string[] };
type Summary = {
  fields: { field_id: string; content: CitedStatement[] | null }[];
  open_gaps: {
    field_id: string;
    reason: "missing" | "vague" | "contradictory";
    current_evidence: FactEvidence[];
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

async function post<T>(path: string, options: RequestInit): Promise<T> {
  const response = await fetch(path, { method: "POST", ...options, cache: "no-store" });
  if (!response.ok) throw new Error("Intake request failed");
  return response.json();
}

export function reviewIntake(input: FormData) {
  const file = input.get("file");
  if (file instanceof File) {
    return post<Review>("/api/intake", {
      headers: { "Content-Type": "application/octet-stream" },
      body: file,
    });
  }
  return post<Review>("/api/intake", {
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text: input.get("text"), date: input.get("date") || null }),
  });
}

export function generateOutputs(sessionId: string, chatIds: string[]) {
  return post<IntakeOutput | Escalated>(`/api/intake/${encodeURIComponent(sessionId)}/outputs`, {
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ chat_ids: chatIds }),
  });
}
