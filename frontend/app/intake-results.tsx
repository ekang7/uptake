import type { FactEvidence, IntakeOutput, TimelineRow } from "./intake-api";

const sectionTitles: Record<string, string> = {
  chief_complaint: "Chief complaint",
  subjective: "Subjective",
  review_of_systems: "Review of systems",
  objective: "Objective",
  assessment: "Assessment",
  plan: "Plan",
  patient_notes: "Patient notes",
};

function label(id: string) {
  const name = id.split(".").pop()!.replaceAll("_", " ");
  return name.charAt(0).toUpperCase() + name.slice(1);
}

function Sources({ evidence }: { evidence: FactEvidence[] }) {
  if (!evidence.length) return <span className="ml-2 text-stone-700">Source unavailable</span>;

  return (
    <details className="ml-2 inline-block max-w-full align-baseline">
      <summary className="cursor-pointer font-medium text-teal-900 underline underline-offset-2">
        {evidence.length === 1 ? "Source quote" : `Source quotes (${evidence.length})`}
      </summary>
      {evidence.map(({ chat_id, message_id, quote }, index) => (
        <figure key={index} className="my-2 border-l-2 border-teal-700 bg-stone-50 px-3 py-2">
          <blockquote className="whitespace-pre-wrap break-words">{quote}</blockquote>
          <figcaption className="mt-1 break-all text-sm text-stone-700">Chat {chat_id} · Message {message_id}</figcaption>
        </figure>
      ))}
    </details>
  );
}

function Timeline({ rows }: { rows: TimelineRow[] }) {
  const sorted = [...rows].sort((a, b) => a.date.localeCompare(b.date));
  const rated = sorted.filter((row) => row.severity != null);

  return (
    <section className="workspace-panel" aria-labelledby="timeline-title">
      <h2 id="timeline-title">Symptom timeline</h2>
      {!sorted.length ? <p>No timeline entries.</p> : (
        <>
          {rated.length ? (
            <figure className="mb-6">
              <figcaption className="mb-2 font-semibold">Reported severity over time (0–10)</figcaption>
              <ul className="space-y-3">
                {rated.map((row, index) => (
                  <li key={index}>
                    <div className="flex flex-wrap justify-between gap-x-3">
                      <span>{row.date}{row.date_kind === "reported" && " (reported)"} · {row.symptom}</span>
                      <span>{row.severity}/10</span>
                    </div>
                    <div aria-hidden="true" className="mt-1 h-2 w-full rounded bg-stone-200">
                      <div className="h-full rounded bg-teal-700" style={{ width: `${row.severity! * 10}%` }} />
                    </div>
                  </li>
                ))}
              </ul>
            </figure>
          ) : <p className="mb-4">No severity ratings to chart.</p>}
          <div tabIndex={0} role="region" aria-label="Timeline table" className="overflow-x-auto">
            <table className="w-full border-collapse text-left">
              <caption className="sr-only">Timeline entries in date order</caption>
              <thead>
                <tr>{["Date", "Symptom", "Attribute", "Value", "Severity", "Source"].map((column) => (
                  <th key={column} scope="col" className="border-b border-stone-400 px-2 py-2">{column}</th>
                ))}</tr>
              </thead>
              <tbody>
                {sorted.map((row, index) => (
                  <tr key={index} className="border-b border-stone-200 align-top">
                    <td className="whitespace-nowrap p-2">{row.date}{row.date_kind === "reported" && " (reported)"}</td>
                    <td className="p-2">{row.symptom}</td>
                    <td className="p-2">{label(row.attribute)}</td>
                    <td className="p-2">{String(row.value)}</td>
                    <td className="whitespace-nowrap p-2">{row.severity == null ? "—" : `${row.severity}/10`}</td>
                    <td className="min-w-36 p-2"><Sources evidence={[row.source]} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </section>
  );
}

export function IntakeResults({ output, titles }: { output: IntakeOutput; titles: Map<string, string> }) {
  const { summary, timeline, facts } = output;
  const evidence = new Map(facts.map((fact) => [fact.id, fact.evidence]));
  const sections = new Map<string, typeof summary.fields>();
  for (const field of summary.fields) {
    const section = field.field_id.split(".")[0];
    const fields = sections.get(section) ?? [];
    fields.push(field);
    sections.set(section, fields);
  }
  for (const section of ["objective", "assessment", "plan"]) {
    if (!sections.has(section)) sections.set(section, [{ field_id: section, content: null }]);
  }

  function statement({ text, fact_ids }: { text: string; fact_ids: string[] }, index: number) {
    return (
      <div key={index} className="my-2">
        {text}<Sources evidence={fact_ids.flatMap((id) => evidence.get(id) ?? [])} />
      </div>
    );
  }

  function downloadJson() {
    const url = URL.createObjectURL(new Blob([JSON.stringify(output, null, 2)], { type: "application/json" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = "uptake-summary.json";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  return (
    <div className="space-y-5 [overflow-wrap:anywhere]">
      <div className="flex flex-wrap gap-3 print:hidden">
        <button type="button" onClick={() => window.print()}>Print / Save as PDF</button>
        <button type="button" onClick={downloadJson}>Download JSON</button>
      </div>
      <div className="workspace-panel space-y-5">
        {[...sections].map(([section, fields]) => (
          <section key={section} aria-label={sectionTitles[section] ?? label(section)}>
            <h2>{sectionTitles[section] ?? label(section)}</h2>
            {fields.map(({ field_id, content }) => (
              <div key={field_id} data-field-id={field_id} className="mb-3">
                {field_id !== section && <h3 className="font-medium">{label(field_id)}</h3>}
                {content === null ? <div aria-label="Blank clinician field" className="h-6 border-b border-stone-300" /> : content.map(statement)}
              </div>
            ))}
          </section>
        ))}
        {!!summary.ambiguous_evidence_fact_count && (
          <p>Facts omitted due to ambiguous sources: {summary.ambiguous_evidence_fact_count}</p>
        )}
        {summary.red_flags.length > 0 && (
          <section>
            <h2>Red flags</h2>
            {summary.red_flags.map((flag, index) => (
              <div key={index}>
                {label(flag.category)} ({flag.status})
                {flag.evidence ? <Sources evidence={[flag.evidence]} /> : <p>Source could not be verified</p>}
              </div>
            ))}
          </section>
        )}
        {summary.open_gaps.length > 0 && (
          <section>
            <h2>Open gaps</h2>
            {summary.open_gaps.map((gap) => (
              <div key={gap.field_id}>{label(gap.field_id)} ({gap.reason})
                {gap.current_evidence.length > 0 && <Sources evidence={gap.current_evidence} />}
              </div>
            ))}
          </section>
        )}
        {summary.contradictions.length > 0 && <section><h2>Contradictions</h2>{summary.contradictions.map(statement)}</section>}
        <section>
          <h2>Conversations used</h2>
          {summary.provenance.length ? (
            <ul className="list-disc pl-5">
              {summary.provenance.map((chat) => (
                <li key={chat.chat_id}>
                  {titles.get(chat.chat_id) || chat.chat_id} · {chat.first_message_at?.slice(0, 10) ?? "Unknown start"}
                  {" to "}{chat.last_message_at?.slice(0, 10) ?? "unknown end"}
                </li>
              ))}
            </ul>
          ) : <p>No conversation dates available.</p>}
        </section>
      </div>
      <Timeline rows={timeline} />
    </div>
  );
}
