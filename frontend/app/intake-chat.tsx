"use client";

import { useState, type FormEvent } from "react";
import type { Answer, PatientState, PatientView, Question, SkipStatus } from "./intake-api";

type Status = Answer["status"] | "own_words";
const fieldStyle = "max-w-full rounded border border-stone-500 p-2";

function QuestionField({ question, options }: { question: Question; options: PatientState["answer_options"] }) {
  const [status, setStatus] = useState<Status>("answered");
  const { id, text, answer_type: type, choices } = question;
  const widget = status === "own_words" ? "free_text" : type;
  const answering = status === "answered" || status === "own_words";

  return (
    <fieldset className="rounded border border-stone-300 p-3">
      <legend className="px-1 font-medium">{text}</legend>
      <label className="block">
        <span className="mr-2">Response</span>
        <select name={`${id}-status`} value={status} onChange={(event) => setStatus(event.target.value as Status)} className={fieldStyle}>
          <option value="answered">Answer</option>
          {(type === "yes_no" || type === "choice") && <option value="own_words">Answer in my own words</option>}
          {Object.entries(options).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
      </label>
      <div hidden={!answering} className="mt-2">
        {widget === "choice" || widget === "yes_no" ? (
          (type === "yes_no" ? ["Yes", "No"] : choices ?? []).map((choice) => (
            <label key={choice} className="mr-2 inline-flex items-center gap-2 rounded border border-stone-400 px-3 py-2">
              <input type="radio" name={id} value={choice} required={answering} disabled={!answering} />
              {choice}
            </label>
          ))
        ) : (
          <label className="block">
            <span className="mb-1 block">{type === "scale" ? "Rating (0–10)" : type === "date" ? "Date" : "Your answer"}</span>
            {widget === "free_text" ? (
              <textarea name={id} rows={2} required={answering} disabled={!answering}
                onChange={(event) => event.target.setCustomValidity(event.target.value.trim() ? "" : "Enter an answer or choose a skip option.")}
                className={`w-full ${fieldStyle}`} />
            ) : (
              <input name={id} required={answering} disabled={!answering}
                type={type === "scale" ? "number" : "date"} min={type === "scale" ? 0 : "0001-01-01"}
                max={type === "scale" ? 10 : "9999-12-31"} step={type === "scale" ? "any" : undefined} className={fieldStyle} />
            )}
          </label>
        )}
      </div>
    </fieldset>
  );
}

export function IntakeChat({ state, busy, send }: { state: PatientState; busy: boolean; send: (answers: Answer[]) => void }) {
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    send(state.questions.map(({ id, answer_type }): Answer => {
      const status = data.get(`${id}-status`);
      if (status === "own_words") return { question_id: id, status: "answered", value: String(data.get(id)), own_words: true };
      if (status !== "answered") return { question_id: id, status: status as SkipStatus };
      const value = String(data.get(id));
      return { question_id: id, status, value: answer_type === "yes_no" ? value === "Yes" : answer_type === "scale" ? Number(value) : value };
    }));
  }

  return (
    <form onSubmit={submit} className="workspace-panel max-w-2xl">
      <p className="mb-4">Round {state.round}. You can skip any question using its response menu.</p>
      <fieldset disabled={busy} className="space-y-4">
        <legend className="sr-only">Follow-up questions</legend>
        {state.questions.map((question) => <QuestionField key={question.id} question={question} options={state.answer_options} />)}
        <button className="primary">Submit answers</button>
      </fieldset>
    </form>
  );
}

const patientSections = {
  concerns: "Concerns",
  questions_and_goals: "Questions and goals",
  patient_reported_measurements_and_results: "Patient-reported measurements and results",
  ai_suggestions_and_researched_conditions: "AI suggestions and researched conditions",
} satisfies Record<keyof PatientView, string>;

export function PatientSummary({ result }: { result: PatientView }) {
  return (
    <div className="space-y-4">
      {Object.entries(patientSections).map(([key, title]) => {
        const entries = result[key as keyof PatientView];
        return entries.length > 0 && (
          <section key={key}>
            <h2>{title}</h2>
            <ul className="list-disc pl-5">{entries.map(({ text }, index) => <li key={index}>{text}</li>)}</ul>
          </section>
        );
      })}
    </div>
  );
}
