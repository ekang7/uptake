"use client";
import { useState } from "react";
import * as api from "@/lib/api";
import type { ConversationInfo, EscalationState, QuestionBatch, SummaryResponse } from "@/lib/types";
import { Escalation } from "./Escalation";
import { Picker } from "./Picker";
import { PlainSummary } from "./PlainSummary";
import { Questions } from "./Questions";
import { Upload } from "./Upload";

type Step =
  | { name: "upload" }
  | { name: "pick"; sessionId: string; conversations: ConversationInfo[] }
  | { name: "questions"; batch: QuestionBatch }
  | { name: "summary"; data: SummaryResponse }
  | { name: "escalated"; escalation: EscalationState };

// shortcut: state lives in memory, so a reload restarts the flow; persist the session id once the API exists (D2).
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

  // Every response that carries escalation state goes through this check before the flow moves on.
  const next = async (sessionId: string): Promise<Step> => {
    const batch = await api.getQuestions(sessionId);
    if (batch.escalation.escalated) return { name: "escalated", escalation: batch.escalation };
    if (batch.questions.length) return { name: "questions", batch };
    return { name: "summary", data: await api.getSummary(sessionId) };
  };

  if (step.name === "escalated") return <Escalation message={step.escalation.message} />;

  return (
    <div className="space-y-4">
      {error && <p role="alert" className="text-red-700">{error}. Please try again.</p>}
      {step.name === "upload" && (
        <Upload
          busy={busy}
          onUpload={(req, file) => run(async () => {
            const { session_id, escalation } = await api.upload(req, file);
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
      {step.name === "summary" && <PlainSummary {...step.data} />}
      {busy && <p role="status">Working…</p>}
    </div>
  );
}
