"use client";
import { useRef, useState, type DragEvent } from "react";
import type { UploadRequest } from "@/lib/types";
import { Composer, FileCard, Mark, Paperclip, TextBox } from "./Chat";

export type Export = "chatgpt" | "claude";
export const EXPORT_LABEL = { chatgpt: "ChatGPT export", claude: "Claude export" } as const;

/** A zip is a ChatGPT export; a bare conversations.json is told apart by its first conversation's keys. */
export async function sourceOf(file: File): Promise<Export> {
  if (file.name.toLowerCase().endsWith(".zip")) return "chatgpt";
  const head = await file.slice(0, 1 << 20).text();
  const [mapping, messages] = [head.indexOf('"mapping"'), head.indexOf('"chat_messages"')];
  return messages >= 0 && (mapping < 0 || messages < mapping) ? "claude" : "chatgpt";
}

const CARDS = [
  { title: "ChatGPT export", hint: "Settings → Data controls → Export data. Attach the .zip.", file: true },
  { title: "Claude export", hint: "Settings → Privacy → Export data. Unzip, attach conversations.json.", file: true },
  { title: "Paste a conversation", hint: "Copy a chat from any app and paste it below.", file: false },
];

/** The empty state: a greeting, the composer and suggestion cards, as on a new chat. Files can also be dropped anywhere. */
export function Upload({ busy, onUpload }: { busy: boolean; onUpload: (req: UploadRequest, file?: File) => void }) {
  const [text, setText] = useState("");
  const [file, setFile] = useState<{ file: File; source: Export }>();
  const [dragging, setDragging] = useState(false);
  const picker = useRef<HTMLInputElement>(null);
  const box = useRef<HTMLDivElement>(null);

  const attach = async (f?: File) => {
    if (f) setFile({ file: f, source: await sourceOf(f) });
  };
  const send = () => file
    ? onUpload({ source: file.source }, file.file)
    : onUpload({ source: "paste", pasted_text: text.trim() });
  const drop = (e: DragEvent) => {
    e.preventDefault();
    setDragging(false);
    void attach(e.dataTransfer.files[0]);
  };

  return (
    <section
      className="relative flex flex-1 flex-col items-center justify-center px-4 pb-8"
      onDragOver={(e) => { e.preventDefault(); setDragging(true); }}
      onDragLeave={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node)) setDragging(false); }}
      onDrop={drop}
    >
      <div className="w-full max-w-2xl motion-safe:animate-rise">
        <div className="mb-8 flex flex-col items-center text-center">
          <Mark size={44} />
          <h1 className="mt-5 text-3xl font-semibold tracking-tight sm:text-4xl">Let’s get you ready for your visit</h1>
          <p className="mt-3 max-w-lg text-balance text-stone-500">
            Bring the AI chats where you talked about your skin. I’ll pull out what matters for your
            dermatologist and ask a few quick questions to fill the gaps.
          </p>
        </div>

        <input ref={picker} type="file" accept=".json,.zip" className="hidden"
          onChange={(e) => { void attach(e.target.files?.[0]); e.target.value = ""; }} />
        <div ref={box}>
          <Composer
            busy={busy}
            canSend={!!file || !!text.trim()}
            onSend={send}
            above={file && (
              <FileCard name={file.file.name} bytes={file.file.size} label={EXPORT_LABEL[file.source]}
                onRemove={() => setFile(undefined)} />
            )}
            leading={(
              <button type="button" aria-label="Attach an export file" onClick={() => picker.current?.click()}
                className="grid size-10 shrink-0 place-items-center rounded-full text-stone-500 transition hover:bg-stone-100 hover:text-stone-900 dark:hover:bg-stone-700 dark:hover:text-stone-100">
                <Paperclip />
              </button>
            )}
          >
            <TextBox value={text} onChange={setText} autoFocus disabled={busy || !!file}
              label="Paste a conversation"
              placeholder={file ? "Press send to upload" : "Paste a conversation, or attach an export"} />
          </Composer>
        </div>

        <div className="mt-4 grid gap-2 sm:grid-cols-3">
          {CARDS.map((c) => (
            <button key={c.title} type="button" disabled={busy}
              onClick={() => c.file ? picker.current?.click() : box.current?.querySelector("textarea")?.focus()}
              className="group rounded-2xl border border-stone-200 bg-white/60 p-3.5 text-left transition hover:-translate-y-0.5 hover:border-teal-600/40 hover:bg-white hover:shadow-sm dark:border-stone-700 dark:bg-stone-800/40 dark:hover:bg-stone-800">
              <span className="block text-sm font-medium group-hover:text-teal-800 dark:group-hover:text-teal-300">{c.title}</span>
              <span className="mt-0.5 block text-xs leading-5 text-stone-500">{c.hint}</span>
            </button>
          ))}
        </div>
      </div>

      {dragging && (
        <div className="pointer-events-none absolute inset-3 grid place-items-center rounded-3xl border-2 border-dashed border-teal-600 bg-teal-50/80 backdrop-blur-sm dark:bg-teal-950/80">
          <p className="text-lg font-medium text-teal-800 dark:text-teal-200">Drop your export to add it</p>
        </div>
      )}
    </section>
  );
}
