import { useState } from "react";
import { exportSummary, MOCK } from "@/lib/api";
import { day, fieldLabel } from "@/lib/format";
import type { ClinicalFact, ProviderSessionView, SummaryField } from "@/lib/types";
import { Timeline } from "./Timeline";
import { button } from "./ui";

const ASSERTED = { patient: "patient-reported", ai_suggestion: "AI-suggested", clinician_reported: "clinician-reported (via patient)" };

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="space-y-2">
      <h2 className="border-b border-gray-400 text-xl font-semibold">{title}</h2>
      {children}
    </section>
  );
}

function Fields({ fields, facts }: { fields: SummaryField[]; facts: Map<string, ClinicalFact> }) {
  return fields.map((field) => (
    <div key={field.field_id}>
      <h3 className="font-medium">{fieldLabel(field.field_id)}</h3>
      {field.sentences.map((s, i) => (
        <p key={i}>
          {s.text}
          {s.fact_ids.flatMap((id) => facts.get(id)?.evidence.map((e, j) => (
            <a key={id + j} className="ml-1 text-sm underline" href={`#q-${id}-${j}`} title={e.quote}>[{id}]</a>
          )) ?? [<span key={id} className="ml-1 text-sm text-red-700">[missing source {id}]</span>])}
        </p>
      ))}
    </div>
  ));
}

export function ProviderView({ view }: { view: ProviderSessionView }) {
  const { summary } = view;
  const [exportError, setExportError] = useState("");
  const download = (kind: "pdf" | "json") => {
    setExportError("");
    exportSummary(view.session_id, kind).catch((e: Error) => setExportError(e.message));
  };
  const facts = new Map(view.facts.map((f) => [f.id, f]));
  const historyUpdates = view.questions.filter((q) => q.kind === "history_update");

  return (
    <div className="space-y-8">
      <div className="flex gap-2">
        {(["pdf", "json"] as const).map((kind) => (
          <button key={kind} type="button" className={button} disabled={MOCK || !summary} onClick={() => download(kind)}>
            Export {kind.toUpperCase()}
          </button>
        ))}
      </div>
      {exportError && <p role="alert" className="text-red-700">{exportError}</p>}

      {summary ? (
        <>
          <Section title="Subjective"><Fields fields={summary.subjective} facts={facts} /></Section>
          {["Objective", "Assessment", "Plan"].map((title) => (
            <Section key={title} title={title}><div className="h-12" /></Section>
          ))}
          <Section title="Patient notes (outside SOAP)"><Fields fields={summary.patient_notes} facts={facts} /></Section>
          <Section title="Open gaps">
            <ul className="list-disc pl-5">
              {summary.open_gaps.map((g) => <li key={g.field_id + g.reason}>{fieldLabel(g.field_id)}: {g.reason}</li>)}
            </ul>
          </Section>
          <Section title="Contradictions">
            {summary.contradictions.length ? (
              <Fields
                facts={facts}
                fields={summary.contradictions.map((c, i) => ({
                  field_id: c.field_ids[0] ?? `contradiction ${i + 1}`,
                  sentences: [{ text: c.description, fact_ids: c.fact_ids }],
                }))}
              />
            ) : <p>None found.</p>}
          </Section>
        </>
      ) : <p>No summary: the session has not been rendered.</p>}

      <Section title="Symptom timeline"><Timeline rows={view.timeline} /></Section>

      {historyUpdates.length > 0 && (
        <Section title="History update questions">
          {historyUpdates.map((q) => (
            <div key={q.id}>
              <p>{q.text}</p>
              {q.history_evidence?.map((e, i) => (
                <p key={i} className="text-sm">
                  <a className="underline" href={`#m-${e.message_id}`}>“{e.quote}”</a>
                </p>
              ))}
            </div>
          ))}
        </Section>
      )}

      {summary && (
        <Section title="Data provenance">
          <p>{day(summary.provenance.date_from)} to {day(summary.provenance.date_to)}</p>
          <ul className="list-disc pl-5">
            {summary.provenance.chats.map((c) => <li key={c.chat_id}>{c.chat_title} ({c.source})</li>)}
          </ul>
        </Section>
      )}

      <Section title="Source messages">
        {view.messages.map((m) => {
          const cited = view.facts.flatMap((f) =>
            f.evidence.map((e, j) => ({ f, e, anchor: `q-${f.id}-${j}` })).filter(({ e }) => e.message_id === m.id),
          );
          return (
            <article key={m.id} id={`m-${m.id}`} className="rounded-md border border-gray-300 p-3 target:border-blue-700 target:border-2">
              <p className="text-sm opacity-70">{m.chat_title} · {m.source} · {m.role} · {day(m.timestamp)}</p>
              <p className="whitespace-pre-wrap">{m.text}</p>
              {cited.map(({ f, e, anchor }) => (
                <p key={anchor} id={anchor} className="text-sm target:border-2 target:border-blue-700">
                  [{f.id}] {f.negated && "denies "}{f.name} · {ASSERTED[f.asserted_by]} · subject: {f.subject} ·{" "}
                  <mark>“{e.quote}”</mark>
                </p>
              ))}
            </article>
          );
        })}
      </Section>
    </div>
  );
}
