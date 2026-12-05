"use client";
import { useState } from "react";
import { day } from "@/lib/format";
import type { ConversationInfo } from "@/lib/types";
import { button } from "./ui";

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
    <section className="space-y-4">
      <h2 className="text-xl font-semibold">Choose what to include</h2>
      <p>Unticked conversations are not used or checked.</p>
      <ul className="space-y-2">
        {conversations.map((c) => (
          <li key={c.chat_id}>
            <label className="flex gap-3 rounded-md border border-gray-300 p-3">
              <input type="checkbox" checked={selected.has(c.chat_id)} onChange={() => toggle(c.chat_id)} />
              <span>
                <span className="font-medium">{c.chat_title}</span>
                <span className="block text-sm opacity-70">
                  {c.health_relevant ? "Looks health-related" : "Doesn't look health-related"} · {c.source} ·{" "}
                  {c.message_count} messages · {day(c.first_at)} to {day(c.last_at)}
                </span>
              </span>
            </label>
          </li>
        ))}
      </ul>
      <button className={button} disabled={busy || !selected.size} onClick={() => onSubmit([...selected])}>
        Continue with {selected.size} selected
      </button>
    </section>
  );
}
