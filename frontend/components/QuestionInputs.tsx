"use client";
import type { AnswerValue, PatientQuestion, TerminalAnswer } from "@/lib/types";
import { chip, input } from "./ui";

export const OPT_OUTS: Record<TerminalAnswer, string> = {
  dont_know: "Not sure",
  prefer_not_to_say: "Prefer not to say",
  not_applicable: "Doesn't apply",
};

export function Widget({ q, value, onChange }: {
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

export function OptOuts({ selected, onChange }: {
  selected?: TerminalAnswer; onChange: (value: TerminalAnswer) => void;
}) {
  return (
    <div className="flex flex-wrap gap-2">
      {(Object.keys(OPT_OUTS) as TerminalAnswer[]).map((option) => (
        <button
          type="button" key={option} className={chip(selected === option)}
          aria-pressed={selected === option} onClick={() => onChange(option)}
        >
          {OPT_OUTS[option]}
        </button>
      ))}
    </div>
  );
}
