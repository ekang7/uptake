"use client";

import { useEffect, useRef, useState } from "react";
import type { AnswerSubmission, AnswerValue, PatientQuestion, QuestionBatch, TerminalAnswer } from "@/lib/types";
import { OptOuts, OPT_OUTS, Widget } from "./QuestionInputs";
import { button } from "./ui";

const questionBubble = "w-fit max-w-[85%] rounded-xl bg-gray-100 px-4 py-2 text-gray-900";

function answerText(answer: AnswerSubmission) {
  if (answer.terminal) return OPT_OUTS[answer.terminal];
  const { value } = answer;
  if (Array.isArray(value)) return value.join(", ");
  if (typeof value === "boolean") return value ? "Yes" : "No";
  return typeof value === "number" ? `${value} / 10` : value;
}

function AnswerBox({ q, busy, onSubmit }: {
  q: PatientQuestion; busy: boolean; onSubmit: (answer: AnswerSubmission) => void;
}) {
  const [draft, setDraft] = useState<{ value?: AnswerValue; terminal?: TerminalAnswer }>({});
  const { value, terminal } = draft;

  return (
    <form onSubmit={(event) => {
      event.preventDefault();
      if (terminal) onSubmit({ question_id: q.id, terminal });
      else if (value !== undefined) onSubmit({ question_id: q.id, value });
    }}>
      <fieldset aria-labelledby={q.id} disabled={busy} className="space-y-3">
        <Widget q={q} value={value} onChange={(value) => setDraft({ value })} />
        <OptOuts selected={terminal} onChange={(terminal) => setDraft({ terminal })} />
        <button className={button} disabled={value === undefined && !terminal}>Send answer</button>
      </fieldset>
    </form>
  );
}

export function Chat({ batch, busy, onSubmit }: {
  batch: QuestionBatch; busy: boolean; onSubmit: (answer: AnswerSubmission) => void;
}) {
  const current = batch.questions[0];
  const done = batch.state === "COMPLETE";
  const transcript = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const view = transcript.current;
    if (view) view.scrollTop = view.scrollHeight;
  }, [batch.history.length, current?.id, done]);

  return (
    <section aria-label="Follow-up chat" className="space-y-4">
      <div ref={transcript} role="log" aria-label="Conversation" tabIndex={0}
        className="max-h-[55vh] space-y-3 overflow-y-auto rounded-xl border border-gray-200 p-4">
        <ol className="space-y-3">
          {batch.history.map(({ question, answer }) => (
            <li key={answer.question_id} className="space-y-2">
              <p className={questionBubble}><span className="sr-only">Uptake </span>{question}</p>
              <p className="ml-auto w-fit max-w-[85%] whitespace-pre-wrap break-words rounded-xl bg-blue-700 px-4 py-2 text-white">
                <span className="sr-only">You </span>{answerText(answer)}
              </p>
            </li>
          ))}
        </ol>
        {current && <p id={current.id} className={questionBubble}>{current.text}</p>}
        {!current && (done
          ? <p className={questionBubble}>You’re done. We’re preparing your summary.</p>
          : <p className={questionBubble}>
              <span aria-hidden className="motion-safe:animate-pulse">•••</span>
              <span className="sr-only">Preparing your next question</span>
            </p>)}
      </div>
      {current && <AnswerBox key={current.id} q={current} busy={busy} onSubmit={onSubmit} />}
    </section>
  );
}
