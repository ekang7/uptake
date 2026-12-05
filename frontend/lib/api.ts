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

// fetch rejects, without a status, when the API cannot be reached: a dropped connection, a deploy, or the
// dev server reloading. Every request but upload is safe to resend, so it retries for about 7 seconds.
async function send(path: string, init?: RequestInit, retries = 4): Promise<Response> {
  for (let attempt = 0; ; attempt++) {
    let res: Response;
    try {
      res = await fetch(BASE + path, {
        cache: "no-store", ...init, headers: { ...init?.headers, Authorization: `Bearer ${TOKEN}` },
      });
    } catch (e) {
      if (attempt >= retries) throw new Error("Couldn’t reach Uptake", { cause: e });
      await new Promise((r) => setTimeout(r, 500 * 2 ** attempt));
      continue;
    }
    if (!res.ok) throw new ApiError(res.status);
    return res;
  }
}
const http = async <T>(path: string, init?: RequestInit) => (await send(path, init)).json() as Promise<T>;
const post = <T>(path: string, body: unknown) =>
  http<T>(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
const at = (id: string) => `/sessions/${encodeURIComponent(id)}`;

const status = (state: SessionStatus["state"]): SessionStatus => ({ session_id: "demo", state });

export async function upload(req: UploadRequest, file?: File): Promise<SessionStatus> {
  if (MOCK) {
    mock.resetChat();
    return status("INGESTED");
  }
  const form = new FormData();
  for (const [key, value] of Object.entries(req)) if (value != null) form.append(key, value);
  if (file) form.append("file", file);
  // Not retried: a resent upload would start a second intake.
  return (await send("/sessions", { method: "POST", body: form }, 0)).json();
}

export async function getConversations(id: string): Promise<ConversationList> {
  if (MOCK) return { session_id: id, conversations: mock.conversations };
  return http(`${at(id)}/conversations`);
}

export async function setSelection(id: string, req: SetSelectionRequest): Promise<SessionStatus> {
  if (MOCK) {
    mock.selectChat();
    return status(mock.chatState());
  }
  return post(`${at(id)}/selection`, req);
}

export async function getQuestions(id: string): Promise<QuestionBatch> {
  if (MOCK) return mock.chatBatch(id);
  return http(`${at(id)}/questions`);
}

export async function postAnswers(id: string, req: PostAnswersRequest): Promise<SessionStatus> {
  if (MOCK) {
    mock.saveChatAnswers(id, req.answers);
    return status(mock.chatState());
  }
  return post(`${at(id)}/answers`, req);
}

export async function getSummary(id: string): Promise<SummaryResponse> {
  if (MOCK) return { session_id: id, summary: mock.summary, facts: mock.facts };
  return http(`${at(id)}/summary`);
}

export async function getProviderView(id: string): Promise<ProviderSessionView> {
  if (MOCK) return { ...mock.providerView, session_id: id };
  return http(`${at(id)}/provider`);
}

export async function exportSummary(id: string, kind: "pdf" | "json"): Promise<void> {
  const url = URL.createObjectURL(await (await send(`${at(id)}/export/${kind}`)).blob());
  Object.assign(document.createElement("a"), { href: url, download: `summary.${kind}` }).click();
  URL.revokeObjectURL(url);
}

/** Demo only: the provider PDF in a new tab. The tab opens during the click, so popup blockers allow it. */
export async function openPdf(id: string): Promise<void> {
  const tab = window.open("", "_blank");
  try {
    const url = URL.createObjectURL(await (await send(`${at(id)}/export/pdf`)).blob());
    if (tab) tab.location.href = url;
    else Object.assign(document.createElement("a"), { href: url, download: "summary.pdf" }).click();
    setTimeout(() => URL.revokeObjectURL(url), 60_000);
  } catch (e) {
    tab?.close();
    throw e;
  }
}
