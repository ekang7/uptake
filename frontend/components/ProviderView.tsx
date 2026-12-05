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

// Each sentence is followed by links to the exact quotes behind it.
function Fields({ fields, facts }: { fields: SummaryField[]; facts: Map<string, ClinicalFact> }) {
  return fields.map((field) => (
    <div key={field.field_id}>
      <h3 className="font-medium">{fieldLabel(field.field_id)}</h3>
      {field.sentences.map((s, i) => (
        <p key={i}>
          {s.text}
          {s.fact_ids.flatMap((id) => facts.get(id)?.evidence.map((e, j) => (
            <a key={id + j} className="ml-1 text-sm underline" href={`#m-${e.message_id}`} title={e.quote}>[{id}]</a>
          )) ?? [<span key={id} className="ml-1 text-sm text-red-700">[missing source {id}]</span>])}
        </p>
      ))}
    </div>
  ));
}

function Marked({ text, quotes }: { text: string; quotes: string[] }) {
  // shortcut: exact match only; a whitespace-normalized quote is listed under the fact but not highlighted.
  const spans = quotes.map((q) => [text.indexOf(q), q.length]).filter(([start]) => start >= 0).sort((a, b) => a[0] - b[0]);
  const out: React.ReactNode[] = [];
  let end = 0;
  for (const [start, length] of spans) {
    if (start + length <= end) continue;
    const from = Math.max(start, end);
    out.push(text.slice(end, from), <mark key={from}>{text.slice(from, start + length)}</mark>);
    end = start + length;
  }
  return <p className="whitespace-pre-wrap">{out}{text.slice(end)}</p>;
}

export function ProviderView({ view }: { view: ProviderSessionView }) {
  const { summary, escalation } = view;
  const facts = new Map(view.facts.map((f) => [f.id, f]));
  const redFlags = [...(summary?.red_flags ?? []), ...escalation.red_flags]
    .filter((f, i, all) => f.flag_class !== "none" && all.findIndex((g) => g.message_id === f.message_id) === i);

  return (
    <div className="space-y-8">
      {escalation.escalated && (
        <p role="alert" className="rounded-md border-4 border-red-700 p-3 font-semibold">
          Escalated: possible current emergency. The patient was shown the emergency message and intake ended.
        </p>
      )}
      <div className="flex gap-2">
        {/* Stubbed until the export endpoint exists. */}
        <button className={button} disabled>Export PDF (not yet available)</button>
        <button className={button} disabled>Export JSON (not yet available)</button>
      </div>

      <Section title="Red flags">
        {redFlags.length ? (
          <ul className="list-disc pl-5">
            {redFlags.map((f) => (
              <li key={f.message_id}>
                <strong>{f.flag_class}</strong>{f.matched_rule && ` · ${f.matched_rule}`} ·{" "}
                <a className="underline" href={`#m-${f.message_id}`}>message</a>
              </li>
            ))}
          </ul>
        ) : <p>None flagged.</p>}
      </Section>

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
          const cited = view.facts.flatMap((f) => f.evidence.filter((e) => e.message_id === m.id).map((e) => ({ f, e })));
          return (
            <article key={m.id} id={`m-${m.id}`} className="rounded-md border border-gray-300 p-3 target:border-blue-700 target:border-2">
              <p className="text-sm opacity-70">{m.chat_title} · {m.source} · {m.role} · {day(m.timestamp)}</p>
              <Marked text={m.text} quotes={cited.map(({ e }) => e.quote)} />
              {cited.map(({ f, e }, i) => (
                <p key={i} className="text-sm">
                  [{f.id}] {f.negated && "denies "}{f.name} · {ASSERTED[f.asserted_by]} · subject: {f.subject} · “{e.quote}”
                </p>
              ))}
            </article>
          );
        })}
      </Section>
    </div>
  );
}
