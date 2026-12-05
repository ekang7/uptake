import { fieldLabel } from "@/lib/format";
import type { SummaryResponse } from "@/lib/types";

// shortcut: the API has no plain-language text, so this regroups the cited sentences; add one to Summary if too clinical.
export function PlainSummary({ summary }: SummaryResponse) {
  const sections: [string, string[]][] = [
    ["What you told us", summary.subjective.flatMap((f) => f.sentences.map((s) => s.text))],
    ...summary.patient_notes.map((f): [string, string[]] => [
      f.field_id.endsWith("ai_suggested") ? "Things you looked up or an AI mentioned (not a diagnosis)"
        : f.field_id.endsWith("goals") ? "Your questions and goals"
        : "Measurements and results you reported",
      f.sentences.map((s) => s.text),
    ]),
    ["Things your clinician may still ask about", [...new Set(summary.open_gaps.map((g) => fieldLabel(g.field_id)))]],
  ];

  return (
    <section className="space-y-4">
      <h2 className="text-xl font-semibold">Your visit summary</h2>
      <p>This is what will be shared with your clinician. It is not a diagnosis or advice.</p>
      {sections.filter(([, items]) => items.length).map(([title, items]) => (
        <div key={title}>
          <h3 className="font-medium">{title}</h3>
          <ul className="list-disc pl-5">{items.map((item) => <li key={item}>{item}</li>)}</ul>
        </div>
      ))}
    </section>
  );
}
