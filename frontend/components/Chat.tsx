"use client";
// Chat building blocks for the patient view: messages, the composer and the answer controls.
import { useState, type CSSProperties, type ReactNode } from "react";
import type { AnswerSubmission, AnswerValue, PatientQuestion, TerminalAnswer } from "@/lib/types";

export const OPT_OUTS: Record<TerminalAnswer, string> = {
  dont_know: "Not sure",
  prefer_not_to_say: "Prefer not to say",
  not_applicable: "Doesn't apply",
};
const NONE = "None of these"; // the backend adds it to every checklist, and it excludes the other options

export function answerText(answer: AnswerSubmission) {
  if (answer.terminal) return OPT_OUTS[answer.terminal];
  const { value } = answer;
  if (Array.isArray(value)) return value.join(", ");
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (typeof value === "number") return `${value} out of 10`;
  return /^\d{4}-\d{2}-\d{2}$/.test(value)
    ? new Date(value + "T12:00").toLocaleDateString("en-US", { dateStyle: "long" })
    : value;
}

// --- Icons ---

const icon = (d: string, size = 18) => (
  <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2}
    strokeLinecap="round" strokeLinejoin="round" aria-hidden>
    <path d={d} />
  </svg>
);
export const ArrowUp = () => icon("M12 19V5M5 12l7-7 7 7");
export const Paperclip = () =>
  icon("m21.4 11.1-9.2 9.2a6 6 0 0 1-8.5-8.5l9.2-9.2a4 4 0 0 1 5.7 5.7l-9.2 9.2a2 2 0 0 1-2.8-2.8l8.5-8.5");
export const FileIcon = () => icon("M14 3v5h5M14 3H6a1 1 0 0 0-1 1v16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V8z", 20);
export const Check = () => icon("M5 12l5 5L20 7", 14);
export const NewChat = () => icon("M12 20h9M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z");
export const Close = () => icon("M18 6 6 18M6 6l12 12", 14);

// --- Messages ---

export function Mark({ size = 28 }: { size?: number }) {
  return (
    <span aria-hidden style={{ width: size, height: size }}
      className="grid shrink-0 place-items-center rounded-full bg-gradient-to-br from-teal-500 to-cyan-700 text-white shadow-sm">
      <svg width={size * 0.5} height={size * 0.5} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2.5} strokeLinecap="round">
        <path d="M7 5v7a5 5 0 0 0 10 0V5" />
      </svg>
    </span>
  );
}

export function Assistant({ children, id }: { children: ReactNode; id?: string }) {
  return (
    <li className="flex gap-3 motion-safe:animate-rise">
      <Mark />
      <div id={id} className="min-w-0 flex-1 pt-0.5 leading-7">
        <span className="sr-only">Uptake: </span>
        {children}
      </div>
    </li>
  );
}

/** Words fade in one after another, like a streamed reply. The full text is in the DOM from the start. */
export function Reveal({ text }: { text: string }) {
  return text.split(/(\s+)/).map((word, i) => (
    <span key={i} className="motion-safe:animate-[rise_0.4s_ease-out_both]" style={{ animationDelay: `${i * 12}ms` }}>
      {word}
    </span>
  ));
}

export function User({ children }: { children: ReactNode }) {
  return (
    <li className="flex justify-end motion-safe:animate-rise">
      <div className="max-w-[80%] whitespace-pre-wrap break-words rounded-3xl bg-stone-100 px-4 py-2.5 leading-7 dark:bg-stone-800">
        <span className="sr-only">You: </span>
        {children}
      </div>
    </li>
  );
}

const size = (bytes: number) =>
  bytes < 1e6 ? `${Math.max(1, Math.round(bytes / 1e3))} KB` : `${(bytes / 1e6).toFixed(1)} MB`;

export function FileCard({ name, bytes, label, onRemove }: {
  name: string; bytes: number; label: string; onRemove?: () => void;
}) {
  return (
    <div className="flex w-fit max-w-full items-center gap-3 rounded-2xl border border-stone-200 bg-white p-2 pr-3 dark:border-stone-700 dark:bg-stone-900">
      <span className="grid size-10 shrink-0 place-items-center rounded-xl bg-teal-600 text-white"><FileIcon /></span>
      <span className="min-w-0 text-sm">
        <span className="block truncate font-medium">{name}</span>
        <span className="block text-stone-500">{label} · {size(bytes)}</span>
      </span>
      {onRemove && (
        <button type="button" onClick={onRemove} aria-label={`Remove ${name}`}
          className="ml-1 grid size-6 place-items-center rounded-full bg-stone-800 text-white hover:bg-stone-600 dark:bg-stone-200 dark:text-stone-900">
          <Close />
        </button>
      )}
    </div>
  );
}

export function Typing({ label }: { label?: string }) {
  return (
    <li className="flex items-center gap-3 motion-safe:animate-rise" role="status">
      <Mark />
      <span className="flex gap-1" aria-hidden>
        {[0, 1, 2].map((i) => (
          <span key={i} className="size-2 rounded-full bg-stone-400 motion-safe:animate-blink" style={{ animationDelay: `${i * 0.15}s` }} />
        ))}
      </span>
      <span className="text-sm text-stone-500">{label ?? <span className="sr-only">Uptake is typing</span>}</span>
    </li>
  );
}

// --- Composer ---

export function Composer({ children, canSend, onSend, busy, leading, above }: {
  children: ReactNode; canSend: boolean; onSend: () => void; busy?: boolean; leading?: ReactNode; above?: ReactNode;
}) {
  return (
    <form
      onSubmit={(e) => { e.preventDefault(); if (canSend && !busy) onSend(); }}
      className="rounded-[28px] border border-stone-200 bg-white p-2 shadow-[0_8px_30px_rgba(28,25,23,0.07)] transition focus-within:border-teal-600/40 focus-within:shadow-[0_8px_30px_rgba(13,148,136,0.12)] dark:border-stone-700 dark:bg-stone-800 dark:focus-within:border-teal-400/40"
    >
      {above && <div className="px-2 pt-1 pb-2">{above}</div>}
      <div className="flex items-end gap-2">
        {leading}
        <div className="flex min-h-10 min-w-0 flex-1 items-center pl-2">{children}</div>
        <button type="submit" disabled={!canSend || busy} aria-label="Send"
          className="grid size-10 shrink-0 place-items-center rounded-full bg-teal-700 text-white transition hover:bg-teal-800 active:scale-95 disabled:bg-stone-200 disabled:text-stone-400 dark:bg-teal-500 dark:text-teal-950 dark:disabled:bg-stone-700 dark:disabled:text-stone-500">
          <ArrowUp />
        </button>
      </div>
    </form>
  );
}

export function TextBox({ value, onChange, placeholder, label, autoFocus, disabled }: {
  value: string; onChange: (value: string) => void; placeholder: string; label: string;
  autoFocus?: boolean; disabled?: boolean;
}) {
  return (
    <textarea
      rows={1} value={value} placeholder={placeholder} aria-label={label} autoFocus={autoFocus} disabled={disabled}
      onChange={(e) => onChange(e.target.value)}
      onKeyDown={(e) => {
        // Enter sends and Shift+Enter starts a new line, as in other chat apps.
        if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
          e.preventDefault();
          e.currentTarget.form?.requestSubmit();
        }
      }}
      className="max-h-52 w-full resize-none bg-transparent py-2 leading-6 outline-none [field-sizing:content] placeholder:text-stone-400 disabled:cursor-not-allowed"
    />
  );
}

export const Hint = ({ children }: { children: ReactNode }) => (
  <span className="py-2 text-stone-400">{children}</span>
);

// --- Answering a question ---

const pill = (on: boolean) =>
  `rounded-full border px-4 py-2 text-sm transition active:scale-95 disabled:opacity-50 ${
    on
      ? "border-teal-700 bg-teal-700 text-white dark:border-teal-400 dark:bg-teal-400 dark:text-teal-950"
      : "border-stone-300 bg-white hover:border-teal-600 hover:bg-teal-50 dark:border-stone-600 dark:bg-transparent dark:hover:border-teal-400 dark:hover:bg-teal-950"
  }`;

/** The quick replies above the composer and the composer itself, for one question. Keyed by question id. */
export function AnswerBar({ q, busy, onSubmit }: {
  q: PatientQuestion; busy: boolean; onSubmit: (answer: AnswerSubmission) => void;
}) {
  const [text, setText] = useState("");
  const [picked, setPicked] = useState<string[]>([]);
  const send = (value: AnswerValue) => onSubmit({ question_id: q.id, value });
  const optOut = (terminal: TerminalAnswer) => onSubmit({ question_id: q.id, terminal });
  const choices = (q.choices ?? []).filter((c) => !Object.values(OPT_OUTS).includes(c));

  const toggle = (c: string) =>
    setPicked((now) => now.includes(c) ? now.filter((x) => x !== c)
      : c === NONE ? [NONE] : [...now.filter((x) => x !== NONE), c]);

  let replies: ReactNode = null;
  if (q.answer_type === "yes_no")
    replies = ([["Yes", true], ["No", false]] as const).map(([label, v]) => (
      <button key={label} type="button" className={pill(false)} disabled={busy} onClick={() => send(v)}>{label}</button>
    ));
  else if (q.answer_type === "choice")
    replies = choices.map((c) => (
      <button key={c} type="button" disabled={busy}
        className={pill(picked.includes(c))} aria-pressed={q.multiple ? picked.includes(c) : undefined}
        onClick={() => (q.multiple ? toggle(c) : send(c))}>
        {q.multiple && picked.includes(c) && <span className="mr-1.5 inline-block align-[-2px]"><Check /></span>}
        {c}
      </button>
    ));
  else if (q.answer_type === "scale")
    replies = (
      <div className="w-full">
        <div className="flex gap-1.5" role="group" aria-label="0 is none, 10 is the worst">
          {Array.from({ length: 11 }, (_, n) => (
            <button key={n} type="button" disabled={busy} onClick={() => send(n)}
              style={{ "--heat": `${n * 10}%` } as CSSProperties}
              className="h-10 min-w-0 flex-1 rounded-xl border border-stone-200 bg-white text-sm font-medium tabular-nums dark:bg-transparent transition hover:-translate-y-0.5 hover:border-transparent hover:bg-[color-mix(in_oklab,#14b8a6,#f43f5e_var(--heat))] hover:text-white active:scale-95 disabled:opacity-50 dark:border-white/15">
              {n}
            </button>
          ))}
        </div>
        <div className="mt-1 flex justify-between text-xs text-stone-500"><span>None</span><span>Worst</span></div>
      </div>
    );

  const free = q.answer_type === "free_text";
  const date = q.answer_type === "date";
  const canSend = free ? !!text.trim() : date ? !!text : q.multiple ? picked.length > 0 : false;

  return (
    <div className="space-y-3">
      {replies && <div className="flex flex-wrap gap-2 motion-safe:animate-rise">{replies}</div>}
      <div className="flex flex-wrap gap-x-1 gap-y-1">
        {(Object.keys(OPT_OUTS) as TerminalAnswer[]).map((t) => (
          <button key={t} type="button" disabled={busy} onClick={() => optOut(t)}
            className="rounded-full px-3 py-1 text-sm text-stone-500 transition hover:bg-stone-100 hover:text-stone-900 disabled:opacity-50 dark:hover:bg-stone-800 dark:hover:text-stone-100">
            {OPT_OUTS[t]}
          </button>
        ))}
      </div>
      <Composer canSend={canSend} busy={busy} onSend={() => send(free ? text.trim() : date ? text : picked)}>
        {free ? (
          <TextBox value={text} onChange={setText} autoFocus disabled={busy}
            placeholder="Type your answer…" label="Your answer" />
        ) : date ? (
          <input type="date" value={text} onChange={(e) => setText(e.target.value)} aria-labelledby={q.id}
            max={new Date().toLocaleDateString("en-CA")} disabled={busy}
            className="w-fit rounded-lg bg-stone-100 px-3 py-1.5 outline-none focus:ring-2 focus:ring-teal-600 dark:bg-stone-700" />
        ) : q.multiple ? (
          <Hint>{picked.length ? picked.join(", ") : "Pick any that apply"}</Hint>
        ) : (
          <Hint>Choose an answer above</Hint>
        )}
      </Composer>
    </div>
  );
}
