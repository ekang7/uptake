"use client";
import { useEffect, useRef, useState } from "react";
import * as api from "@/lib/api";
import type { ConversationInfo, QuestionBatch, SummaryResponse } from "@/lib/types";
import { Chat } from "./Chat";
import { Picker } from "./Picker";
import { PlainSummary } from "./PlainSummary";
import { Upload } from "./Upload";
import { button } from "./ui";

// Only the id is kept, per tab, so another tab cannot replace this one's intake; everything else is re-read from the API.
const SESSION_KEY = "uptake.session";

type Step =
  | { name: "upload" }
  | { name: "restore"; sessionId: string }
  | { name: "pick"; sessionId: string; conversations: ConversationInfo[] }
  | { name: "questions"; batch: QuestionBatch }
  | { name: "summary"; data: SummaryResponse };

async function next(sessionId: string): Promise<Step> {
  const batch = await api.getQuestions(sessionId);
  if (batch.state === "RENDERED") return { name: "summary", data: await api.getSummary(sessionId) };
  if (batch.questions.length || batch.working || batch.state === "COMPLETE") return { name: "questions", batch };
  if (batch.state === "INGESTED") {
    const { conversations } = await api.getConversations(sessionId);
    return { name: "pick", sessionId, conversations };
  }
  throw new Error("The intake has not finished");
}

export function PatientFlow() {
  const [step, setStep] = useState<Step>({ name: "upload" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  // Bumped by every run and by reset, so a request the user walked away from cannot change the page.
  const generation = useRef(0);

  const run = async (action: () => Promise<Step>) => {
    const mine = ++generation.current;
    setBusy(true);
    setError("");
    try {
      const step = await action();
      if (mine === generation.current) setStep(step);
    } catch (e) {
      if (mine === generation.current) {
        setError(`${e instanceof Error ? e.message : "Something went wrong"}. Please try again.`);
      }
    } finally {
      if (mine === generation.current) setBusy(false);
    }
  };

  // Always available after the upload step, even mid-request: a new intake never needs a restart.
  const reset = () => {
    generation.current++;
    sessionStorage.removeItem(SESSION_KEY);
    setBusy(false);
    setError("");
    setStep({ name: "upload" });
  };
  const startOver = (
    <button type="button" className={button} onClick={reset}>Start a new upload</button>
  );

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

  useEffect(() => {
    if (step.name !== "questions" || step.batch.questions.length || busy) return;
    const sessionId = step.batch.session_id;
    const mine = generation.current;
    let cancelled = false;
    async function poll() {
      try {
        const update = await next(sessionId);
        if (cancelled || mine !== generation.current) return;
        setStep(update);
        setError("");
      } catch {
        if (cancelled || mine !== generation.current) return;
        setError("Couldn’t refresh the intake. Retrying…");
        timer = window.setTimeout(poll, 1000);
      }
    }
    let timer = window.setTimeout(poll, 1000);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [step, busy]);

  return (
    <div className="space-y-4">
      {error && <p role="alert" className="text-red-700">{error}</p>}
      {step.name === "restore" && !busy && (
        <button type="button" className={button} onClick={() => restore(step.sessionId)}>Try again</button>
      )}
      {step.name === "upload" && (
        <Upload
          busy={busy}
          onUpload={(req, file) => run(async () => {
            const { session_id } = await api.upload(req, file);
            sessionStorage.setItem(SESSION_KEY, session_id);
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
            await api.setSelection(step.sessionId, { chat_ids });
            return next(step.sessionId);
          })}
        />
      )}
      {step.name === "questions" && (
        <Chat
          batch={step.batch}
          busy={busy}
          onSubmit={(answer) => run(async () => {
            const batch = step.batch;
            const { state } = await api.postAnswers(batch.session_id, { answers: [answer] });
            if (state === "COMPLETE" || state === "RENDERED") {
              return { name: "questions", batch: {
                ...batch, state: "COMPLETE", questions: [], remaining_in_batch: 0, working: true,
                history: [...batch.history, { question: batch.questions[0].text, answer }],
              } };
            }
            return next(batch.session_id);
          })}
        />
      )}
      {step.name === "summary" && (
        <PlainSummary {...step.data} />
      )}
      {busy && <p role="status">Working…</p>}
      {step.name !== "upload" && startOver}
    </div>
  );
}
