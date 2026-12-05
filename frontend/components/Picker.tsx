"use client";
import { useState } from "react";
import { span } from "@/lib/format";
import type { ConversationInfo } from "@/lib/types";
import { Check } from "./Chat";

const SOURCE = { chatgpt: "ChatGPT", claude: "Claude", paste: "Pasted", portal: "Uptake" } as const;

/** Inline card in the thread: the patient chooses which conversations Uptake may read. */
export function Picker({ conversations, busy, onSubmit }: {
  conversations: ConversationInfo[]; busy: boolean; onSubmit: (chatIds: string[]) => void;
}) {
  const [selected, setSelected] = useState(
    () => new Set(conversations.filter((c) => c.selected).map((c) => c.chat_id)),
  );
  const toggle = (id: string) => {
    const next = new Set(selected);
    if (!next.delete(id)) next.add(id);
    setSelected(next);
  };

  return (
    <div className="mt-3 overflow-hidden rounded-2xl border border-stone-200 bg-white shadow-sm dark:border-stone-700 dark:bg-stone-900">
      <ul className="max-h-[45vh] divide-y divide-stone-100 overflow-y-auto dark:divide-stone-800">
        {conversations.map((c) => {
          const on = selected.has(c.chat_id);
          return (
            <li key={c.chat_id}>
              <label className="relative flex cursor-pointer items-center gap-3 px-4 py-3 transition hover:bg-stone-50 dark:hover:bg-stone-800/60">
                <input type="checkbox" className="peer sr-only" checked={on} onChange={() => toggle(c.chat_id)} />
                <span aria-hidden className={`grid size-5 shrink-0 place-items-center rounded-md border transition peer-focus-visible:ring-2 peer-focus-visible:ring-teal-600 ${
                  on ? "border-teal-700 bg-teal-700 text-white" : "border-stone-300 dark:border-stone-600"}`}>
                  {on && <Check />}
                </span>
                <span className={`min-w-0 flex-1 transition ${on ? "" : "opacity-60"}`}>
                  <span className="block truncate font-medium">{c.chat_title}</span>
                  <span className="block text-sm text-stone-500">
                    {SOURCE[c.source]} · {c.message_count} messages · {span(c.first_at, c.last_at)}
                  </span>
                </span>
                {!c.health_relevant && (
                  <span className="shrink-0 rounded-full bg-stone-100 px-2 py-0.5 text-xs text-stone-500 dark:bg-stone-800">
                    Not health-related
                  </span>
                )}
              </label>
            </li>
          );
        })}
      </ul>
      <div className="flex items-center justify-between gap-3 border-t border-stone-100 bg-stone-50/70 px-4 py-3 dark:border-stone-800 dark:bg-stone-900">
        <span className="text-sm text-stone-500">Only ticked conversations are read.</span>
        <button type="button" disabled={busy || !selected.size} onClick={() => onSubmit([...selected])}
          className="rounded-full bg-teal-700 px-4 py-2 text-sm font-medium text-white transition hover:bg-teal-800 active:scale-95 disabled:bg-stone-200 disabled:text-stone-400 dark:disabled:bg-stone-700">
          Use {selected.size} {selected.size === 1 ? "conversation" : "conversations"}
        </button>
      </div>
    </div>
  );
}
