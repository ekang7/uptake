"use client";
import { useState } from "react";
import type { AnswerSubmission, AnswerValue, PatientQuestion, TerminalAnswer } from "@/lib/types";
import { button, chip, input } from "./ui";

const OPT_OUTS: Record<TerminalAnswer, string> = {
  dont_know: "Not sure",
  prefer_not_to_say: "Prefer not to say",
  not_applicable: "Doesn't apply",
};
type Draft = { value?: AnswerValue; terminal?: TerminalAnswer };

function Widget({ q, value, onChange }: {
  q: PatientQuestion; value?: AnswerValue; onChange: (value?: AnswerValue) => void;
}) {
  if (q.answer_type === "scale")
    return (
      <div className="flex items-center gap-3">
        {/* A click on the untouched midpoint fires no change event, so pointer up records it too. */}
        <input
          type="range" min={0} max={10} className="flex-1" aria-labelledby={q.id}
          value={typeof value === "number" ? value : 5}
          onChange={(e) => onChange(Number(e.target.value))}
          onPointerUp={(e) => onChange(Number(e.currentTarget.value))}
        />
        <output className="w-24 text-sm">{typeof value === "number" ? `${value} / 10` : "Not set"}</output>
      </div>
    );
  if (q.answer_type === "date" || q.answer_type === "free_text") {
    const props = {
      className: input, "aria-labelledby": q.id, value: typeof value === "string" ? value : "",
      onChange: (e: { target: { value: string } }) => onChange(e.target.value.trim() ? e.target.value : undefined),
    };
    return q.answer_type === "date" ? <input type="date" {...props} /> : <textarea rows={3} {...props} />;
  }
  // Opt-out choices are covered by the shared opt-out chips, which send a terminal answer.
  const optOuts = Object.values(OPT_OUTS).map((s) => s.toLowerCase());
  const options: [string, AnswerValue][] = q.answer_type === "yes_no"
    ? [["Yes", true], ["No", false]]
    : (q.choices ?? []).filter((c) => !optOuts.includes(c.toLowerCase())).map((c) => [c, c]);
  return (
    <div className="flex flex-wrap gap-2">
      {options.map(([label, v]) => (
        <button type="button" key={label} className={chip(value === v)} aria-pressed={value === v} onClick={() => onChange(v)}>
          {label}
        </button>
      ))}
    </div>
  );
}

// Give this a key per round so drafts reset.
export function Questions({ questions, busy, onSubmit }: {
  questions: PatientQuestion[]; busy: boolean; onSubmit: (answers: AnswerSubmission[]) => void;
}) {
  const [drafts, setDrafts] = useState<Record<string, Draft>>({});
  const set = (id: string, draft: Draft) => setDrafts((d) => ({ ...d, [id]: draft }));
  const answers = questions.flatMap((q): AnswerSubmission[] => {
    const { value, terminal } = drafts[q.id] ?? {};
    if (terminal) return [{ question_id: q.id, terminal }];
    return value === undefined ? [] : [{ question_id: q.id, value }];
  });

  return (
    <form className="space-y-6" onSubmit={(e) => { e.preventDefault(); onSubmit(answers); }}>
      <h2 className="text-xl font-semibold">A few questions</h2>
      <p>It is fine to skip: pick “Not sure”, “Prefer not to say” or “Doesn’t apply”.</p>
      {questions.map((q) => (
        <fieldset key={q.id} className="space-y-2">
          <legend id={q.id} className="font-medium">{q.text}</legend>
          <Widget q={q} value={drafts[q.id]?.value} onChange={(value) => set(q.id, { value })} />
          <div className="flex flex-wrap gap-2">
            {(Object.keys(OPT_OUTS) as TerminalAnswer[]).map((t) => (
              <button
                type="button" key={t} className={chip(drafts[q.id]?.terminal === t)}
                aria-pressed={drafts[q.id]?.terminal === t} onClick={() => set(q.id, { terminal: t })}
              >
                {OPT_OUTS[t]}
              </button>
            ))}
          </div>
        </fieldset>
      ))}
      <button className={button} disabled={busy || answers.length < questions.length}>Send answers</button>
    </form>
  );
}
