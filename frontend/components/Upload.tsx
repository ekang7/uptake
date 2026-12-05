"use client";
import { useState } from "react";
import type { UploadRequest } from "@/lib/types";
import { button, chip, input } from "./ui";

const SOURCES = { chatgpt: "ChatGPT export", claude: "Claude export", paste: "Paste text" } as const;

export function Upload({ busy, onUpload }: { busy: boolean; onUpload: (req: UploadRequest, file?: File) => void }) {
  const [source, setSource] = useState<UploadRequest["source"]>("chatgpt");
  const [file, setFile] = useState<File>();
  const [text, setText] = useState("");
  const [date, setDate] = useState("");
  const paste = source === "paste";

  return (
    <form
      className="space-y-4"
      onSubmit={(e) => {
        e.preventDefault();
        onUpload(paste ? { source, pasted_text: text, pasted_date: date || null } : { source }, paste ? undefined : file);
      }}
    >
      <h2 className="text-xl font-semibold">Add your conversations</h2>
      <div className="flex flex-wrap gap-2">
        {(Object.keys(SOURCES) as UploadRequest["source"][]).map((s) => (
          <button
            type="button" key={s} className={chip(source === s)} aria-pressed={source === s}
            onClick={() => { if (s !== source) { setSource(s); setFile(undefined); } }}
          >
            {SOURCES[s]}
          </button>
        ))}
      </div>
      {paste ? (
        <>
          <label className="block">
            Conversation text
            <textarea className={input} rows={8} value={text} onChange={(e) => setText(e.target.value)} />
          </label>
          <label className="block">
            Date of the conversation (optional)
            <input type="date" className={input} value={date} onChange={(e) => setDate(e.target.value)} />
          </label>
        </>
      ) : (
        <label className="block">
          Export file (conversations.json{source === "chatgpt" && " or the .zip"})
          <input key={source} type="file" accept=".json,.zip" className={input} onChange={(e) => setFile(e.target.files?.[0])} />
        </label>
      )}
      <button className={button} disabled={busy || (paste ? !text.trim() : !file)}>Upload</button>
    </form>
  );
}
