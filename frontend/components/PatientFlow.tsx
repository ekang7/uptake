"use client";
import { useEffect, useRef, useState } from "react";
import * as api from "@/lib/api";
import type { ConversationInfo, EscalationState, QuestionBatch, SummaryResponse } from "@/lib/types";
import { Escalation } from "./Escalation";
import { Picker } from "./Picker";
import { PlainSummary } from "./PlainSummary";
import { Questions } from "./Questions";
import { Upload } from "./Upload";
import { button } from "./ui";

// Only the id is kept, per tab, so another tab cannot replace this one's intake; everything else is re-read from the API.
const SESSION_KEY = "uptake.session";

type Step =
  | { name: "upload" }
  | { name: "restore"; sessionId: string }
  | { name: "pick"; sessionId: string; conversations: ConversationInfo[] }
  | { name: "questions"; batch: QuestionBatch }
  | { name: "summary"; data: SummaryResponse }
  | { name: "escalated"; escalation: EscalationState };

export function PatientFlow() {
  const [step, setStep] = useState<Step>({ name: "upload" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const run = async (action: () => Promise<Step>) => {
    setBusy(true);
    setError("");
    try {
      setStep(await action());
    } catch (e) {
      setError(e instanceof Error ? e.message : "Something went wrong");
    } finally {
      setBusy(false);
    }
  };

  // Where the session stands, read from the API. Used after every transition and after a reload.
  const next = async (sessionId: string, resume = true): Promise<Step> => {
    const batch = await api.getQuestions(sessionId);
    if (batch.escalation.escalated) return { name: "escalated", escalation: batch.escalation };
    if (batch.questions.length) return { name: "questions", batch };
    if (batch.state === "RENDERED") return { name: "summary", data: await api.getSummary(sessionId) };
    const { conversations } = await api.getConversations(sessionId);
    if (batch.state === "INGESTED") return { name: "pick", sessionId, conversations };
    if (!resume) throw new Error("The intake has not finished");
    // A step failed part way: sending the same selection again continues it.
    const chat_ids = conversations.filter((c) => c.selected).map((c) => c.chat_id);
    await api.setSelection(sessionId, { chat_ids }).catch((err) => {
      // 409: the interrupted request got further in the meantime, so read the session again.
      if (!(err instanceof api.ApiError && err.status === 409)) throw err;
    });
    return next(sessionId, false);
  };

  const restore = (id: string) => {
    setStep({ name: "restore", sessionId: id }); // stays, with a retry button, if the read fails
    void run(() => next(id).catch((err) => {
      if (!(err instanceof api.ApiError && err.status === 404)) throw err;
      sessionStorage.removeItem(SESSION_KEY);
      return { name: "upload" };
    }));
  };

  const restored = useRef(false);
  useEffect(() => {
    // Deferred so the effect itself sets no state.
    queueMicrotask(() => {
      const id = sessionStorage.getItem(SESSION_KEY);
      if (restored.current) return;
      restored.current = true; // once per page load; development mode runs effects twice
      if (id && !api.MOCK) restore(id);
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once per page load
  }, []);

  if (step.name === "escalated") return <Escalation message={step.escalation.message} />;

  return (
    <div className="space-y-4">
      {error && <p role="alert" className="text-red-700">{error}. Please try again.</p>}
      {step.name === "restore" && !busy && (
        <button type="button" className={button} onClick={() => restore(step.sessionId)}>Try again</button>
      )}
      {step.name === "upload" && (
        <Upload
          busy={busy}
          onUpload={(req, file) => run(async () => {
            const { session_id, escalation } = await api.upload(req, file);
            sessionStorage.setItem(SESSION_KEY, session_id);
            if (escalation.escalated) return { name: "escalated", escalation };
            const { conversations } = await api.getConversations(session_id);
            return { name: "pick", sessionId: session_id, conversations };
          })}
        />
      )}
      {step.name === "pick" && (
        <Picker
          conversations={step.conversations}
          busy={busy}
          onSubmit={(chat_ids) => run(async () => {
            const { escalation } = await api.setSelection(step.sessionId, { chat_ids });
            return escalation.escalated ? { name: "escalated", escalation } : next(step.sessionId);
          })}
        />
      )}
      {step.name === "questions" && (
        <Questions
          key={step.batch.round}
          questions={step.batch.questions}
          busy={busy}
          onSubmit={(answers) => run(async () => {
            const id = step.batch.session_id;
            const { escalation } = await api.postAnswers(id, { answers });
            return escalation.escalated ? { name: "escalated", escalation } : next(id);
          })}
        />
      )}
      {step.name === "summary" && (
        <>
          <PlainSummary {...step.data} />
          <button
            type="button" className={button}
            onClick={() => { sessionStorage.removeItem(SESSION_KEY); setStep({ name: "upload" }); }}
          >
            Start a new upload
          </button>
        </>
      )}
      {busy && <p role="status">Working…</p>}
    </div>
  );
}
