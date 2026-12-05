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
    ["Your clinician may still ask about", [...new Set(summary.open_gaps.map((g) => fieldLabel(g.field_id)))]],
  ];

  return (
    <article className="mt-3 overflow-hidden rounded-2xl border border-stone-200 bg-white shadow-sm dark:border-stone-700 dark:bg-stone-900">
      <header className="border-b border-stone-100 bg-gradient-to-r from-teal-50 to-cyan-50 px-5 py-4 dark:border-stone-800 dark:from-teal-950 dark:to-cyan-950">
        <h2 className="font-semibold">Your visit summary</h2>
        <p className="text-sm text-stone-600 dark:text-stone-400">Shared with your clinician. Not a diagnosis or medical advice.</p>
      </header>
      <div className="space-y-5 px-5 py-4">
        {sections.map(([title, items]): [string, string[]] => [title, [...new Set(items)]]) // one fact can back several fields
          .filter(([, items]) => items.length).map(([title, items]) => (
          <section key={title}>
            <h3 className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-teal-800 dark:text-teal-300">{title}</h3>
            <ul className="space-y-1.5">
              {items.map((item) => (
                <li key={item} className="flex gap-2.5 leading-6">
                  <span aria-hidden className="mt-2.5 size-1.5 shrink-0 rounded-full bg-teal-600/60" />
                  {item}
                </li>
              ))}
            </ul>
          </section>
        ))}
      </div>
    </article>
  );
}
