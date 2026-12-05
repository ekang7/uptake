// The only module that talks to the backend (backend/app/api.py). NEXT_PUBLIC_MOCK=1 serves lib/mock.ts instead.
import * as mock from "./mock";
import type {
  ConversationList, PostAnswersRequest, ProviderSessionView, QuestionBatch, SessionStatus,
  SetSelectionRequest, SummaryResponse, UploadRequest,
} from "./types";

export const MOCK = process.env.NEXT_PUBLIC_MOCK === "1";
const BASE = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8100";
// shortcut: one shared token, readable in the browser bundle; demo only, replace with user sign-in before real data.
const TOKEN = process.env.NEXT_PUBLIC_API_TOKEN ?? "";

export class ApiError extends Error {
  constructor(readonly status: number) {
    super(`Request failed (${status})`);
  }
}

async function send(path: string, init?: RequestInit): Promise<Response> {
  const res = await fetch(BASE + path, {
    cache: "no-store", ...init, headers: { ...init?.headers, Authorization: `Bearer ${TOKEN}` },
  });
  if (!res.ok) throw new ApiError(res.status);
  return res;
}
const http = async <T>(path: string, init?: RequestInit) => (await send(path, init)).json() as Promise<T>;
const post = <T>(path: string, body: unknown) =>
  http<T>(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
const at = (id: string) => `/sessions/${encodeURIComponent(id)}`;

// Mock state. In mock mode any upload text or answer containing "chest pain" escalates.
let round = 0;
let escalated = false;
const status = (state: SessionStatus["state"]): SessionStatus => ({
  session_id: "demo",
  state: escalated ? "ESCALATED" : state,
  escalation: escalated ? mock.emergency : mock.calm,
});
const screen = (text: string) => {
  escalated ||= /chest pain/i.test(text);
};

export async function upload(req: UploadRequest, file?: File): Promise<SessionStatus> {
  if (MOCK) {
    round = 0;
    escalated = false;
    screen(req.pasted_text ?? "");
    return status("INGESTED");
  }
  const form = new FormData();
  for (const [key, value] of Object.entries(req)) if (value != null) form.append(key, value);
  if (file) form.append("file", file);
  return http("/sessions", { method: "POST", body: form });
}

export async function getConversations(id: string): Promise<ConversationList> {
  if (MOCK) return { session_id: id, conversations: mock.conversations };
  return http(`${at(id)}/conversations`);
}

export async function setSelection(id: string, req: SetSelectionRequest): Promise<SessionStatus> {
  if (MOCK) return status("QUESTIONING");
  return post(`${at(id)}/selection`, req);
}

export async function getQuestions(id: string): Promise<QuestionBatch> {
  if (MOCK) {
    const questions = escalated ? [] : (mock.rounds[round] ?? []);
    return {
      ...status(questions.length ? "QUESTIONING" : "RENDERED"),
      round: round + 1,
      // Strip provider-only parts, as the API does.
      questions: questions.map(({ id, kind, text, answer_type, choices, priority }) => ({
        id, kind, text, answer_type, choices, priority,
      })),
    };
  }
  return http(`${at(id)}/questions`);
}

export async function postAnswers(id: string, req: PostAnswersRequest): Promise<SessionStatus> {
  if (MOCK) {
    screen(req.answers.map((a) => String(a.value ?? "")).join(" "));
    round += 1;
    return status(round < mock.rounds.length ? "QUESTIONING" : "RENDERED");
  }
  return post(`${at(id)}/answers`, req);
}

export async function getSummary(id: string): Promise<SummaryResponse> {
  if (MOCK) return { session_id: id, summary: mock.summary, facts: mock.facts };
  return http(`${at(id)}/summary`);
}

export async function getProviderView(id: string): Promise<ProviderSessionView> {
  if (MOCK) return id === "escalated" ? mock.escalatedView : { ...mock.providerView, session_id: id };
  return http(`${at(id)}/provider`);
}

export async function exportSummary(id: string, kind: "pdf" | "json"): Promise<void> {
  const url = URL.createObjectURL(await (await send(`${at(id)}/export/${kind}`)).blob());
  Object.assign(document.createElement("a"), { href: url, download: `summary.${kind}` }).click();
  URL.revokeObjectURL(url);
}
