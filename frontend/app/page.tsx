"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import {
  approveSummary, claimIntake, currentAccount, generateOutputs, readApproval, readOutputs, reviewIntake,
  sendAnswers, signIn, signOut, startChat,
  type Answer, type Escalated, type IntakeOutput, type PatientState, type Review,
} from "./intake-api";
import { IntakeChat, PatientSummary } from "./intake-chat";
import { IntakeResults } from "./intake-results";

export default function Home() {
  const [mode, setMode] = useState<"upload" | "paste">("upload");
  const [account, setAccount] = useState<Awaited<ReturnType<typeof currentAccount>> | null>();
  const [review, setReview] = useState<Review>();
  const [selected, setSelected] = useState<string[]>([]);
  const [output, setOutput] = useState<IntakeOutput | Escalated>();
  const [chat, setChat] = useState<PatientState>();
  const [approvedAt, setApprovedAt] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const heading = useRef<HTMLHeadingElement>(null);
  const escalation = output && "status" in output ? output.escalation : chat?.escalation;
  const escalated = output && "status" in output || chat?.state === "ESCALATED";
  const step = !account ? "sign-in" : escalated ? "escalation" : output ? "results" : chat?.state === "RENDERED"
    ? "patient" : chat ? `questions-${chat.round}` : review ? "review" : "input";

  useEffect(() => {
    heading.current?.focus();
  }, [step, account]);

  useEffect(() => {
    currentAccount().then(setAccount, () => setAccount(null));
  }, []);

  function resetIntake() {
    setReview(undefined);
    setSelected([]);
    setOutput(undefined);
    setChat(undefined);
    setApprovedAt(null);
  }

  function showRequestError(failure: unknown, message: string) {
    if (account && failure instanceof Error && failure.message === "401") {
      resetIntake();
      setAccount(null);
      setError("Your session expired. Sign in again.");
      return;
    }
    setError(message);
  }

  async function intake(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    if (mode === "paste" && !String(data.get("text")).trim()) {
      setError("Enter conversation text to continue.");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const nextReview = await reviewIntake(data);
      setSelected(nextReview.conversations.filter((chat) => chat.relevant).map((chat) => chat.chat_id));
      setReview(nextReview);
    } catch (failure) {
      showRequestError(failure, "The conversation review could not be loaded. Try again.");
    } finally {
      setBusy(false);
    }
  }

  async function generate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!review || !selected.length) return;
    const submitter = (event.nativeEvent as SubmitEvent).submitter;
    const interactive = submitter instanceof HTMLButtonElement && submitter.value === "interactive";
    await run(interactive ? "Follow-up questions could not be loaded." : "The visit summary could not be loaded.", async () => {
      if (interactive) {
        setChat(await startChat(review.session_id, selected));
      } else {
        await showOutput(await generateOutputs(review.session_id, selected), review.session_id);
      }
    });
  }

  async function run(message: string, action: () => Promise<void>) {
    setBusy(true);
    setError("");
    try {
      await action();
    } catch (failure) {
      showRequestError(failure, `${message} Try again.`);
    } finally {
      setBusy(false);
    }
  }

  async function showOutput(result: IntakeOutput | Escalated, id: string) {
    if (!("status" in result)) setApprovedAt((await readApproval(id)).approved_at);
    setOutput(result);
  }

  async function submit(answers: Answer[]) {
    if (!review || !chat) return;
    await run("Your answers could not be confirmed.", async () => {
      setChat(await sendAnswers(review.session_id, chat.round, answers));
    });
  }

  async function providerReview() {
    if (!review) return;
    await run("The visit summary could not be loaded.", async () => {
      await showOutput(await readOutputs(review.session_id), review.session_id);
    });
  }

  async function openSummary(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const id = String(new FormData(event.currentTarget).get("sessionId")).trim();
    if (!id) return;
    await run("The saved summary could not be opened.", async () => {
      await claimIntake(id);
      await showOutput(await readOutputs(id), id);
      setReview({ session_id: id, conversations: [] });
    });
  }

  async function approve() {
    if (!review) return;
    await run("Approval could not be confirmed.", async () => {
      setApprovedAt((await approveSummary(review.session_id)).approved_at);
    });
  }

  return (
    <main className="mx-auto max-w-5xl px-4 py-8 sm:px-8 sm:py-12">
      <header className="mb-8 flex items-center justify-between border-b border-stone-300 pb-4 text-xl font-semibold text-teal-900">
        Uptake
        {account && <button type="button" className="text-sm" disabled={busy} onClick={() =>
          run("Sign-out failed.", async () => {
            await signOut();
            resetIntake();
            setAccount(null);
          })}>Sign out</button>}
      </header>
      <h1 ref={heading} tabIndex={-1} className="mb-5 text-3xl font-semibold tracking-tight sm:text-4xl">
        {!account ? "Sign in" : escalated ? "Urgent safety instruction" : output ? "Pre-visit summary" : chat?.state === "RENDERED"
          ? "Patient summary" : chat ? "Follow-up questions" : review ? "Choose conversations" : "Add conversations"}
      </h1>
      {error && <p className="mb-4 font-medium text-red-800" role="alert">{error}</p>}
      <p className="mb-4 empty:mb-0" role="status">
        {busy && "Working…"}
      </p>

      {account === undefined ? <p role="status">Checking sign-in…</p> : !account ? (
        <form className="workspace-panel max-w-md space-y-4" onSubmit={(event) => {
          event.preventDefault();
          const data = new FormData(event.currentTarget);
          void run("Sign-in failed.", async () => setAccount(await signIn(data)));
        }}>
          <label className="block">Email
            <input className="block w-full rounded border border-stone-500 p-2" type="email" name="email" autoComplete="username" required />
          </label>
          <label className="block">Password
            <input className="block w-full rounded border border-stone-500 p-2" type="password" name="password" autoComplete="current-password" required />
          </label>
          <button className="primary" disabled={busy}>Sign in</button>
        </form>
      ) : escalated ? (
        <div role="alert" className="workspace-panel border-red-800 font-semibold text-red-900">
          {escalation?.map((instruction) => <p key={instruction}>{instruction}</p>)}
        </div>
      ) : output && !("status" in output) && review ? (
        <>
          <section className="workspace-panel mb-5 flex flex-wrap items-center gap-3" aria-label="Provider approval">
            <p role="status" className="font-semibold">{approvedAt ? "Provider-approved summary" : "Draft · awaiting provider approval"}</p>
            {approvedAt ? <time dateTime={approvedAt}>{new Date(approvedAt).toLocaleString()}</time> : account.provider && (
              <button type="button" className="primary print:hidden" disabled={busy} onClick={approve}>Approve summary</button>
            )}
          </section>
          <p className="mb-5 break-all text-sm">Session ID <code>{review.session_id}</code></p>
          <IntakeResults output={output} sessionId={review.session_id} titles={new Map(review.conversations.map((chat) => [chat.chat_id, chat.chat_title]))} />
        </>
      ) : chat?.state === "QUESTIONING" ? (
        <IntakeChat key={chat.round} state={chat} busy={busy} send={submit} />
      ) : chat?.state === "RENDERED" ? (
        <div className="workspace-panel space-y-4">
          {chat.result && <PatientSummary result={chat.result} />}
          {review && <p className="break-all text-sm">Session ID <code>{review.session_id}</code></p>}
          <button type="button" className="primary" disabled={busy} onClick={providerReview}>Open visit summary</button>
        </div>
      ) : review ? (
        <form onSubmit={generate} className="workspace-panel max-w-2xl">
          <fieldset disabled={busy}>
            <legend className="mb-3 font-semibold">Conversations to include</legend>
            <p className="mb-4 text-stone-700">Health-relevant conversations are selected initially. Only checked conversations are processed.</p>
            {review.conversations.length === 0 && <p>No conversations were found.</p>}
            {review.conversations.map((chat) => (
              <label key={chat.chat_id} className="flex items-start gap-3 border-t border-stone-200 py-3">
                <input
                  type="checkbox"
                  className="mt-1 size-5 shrink-0 accent-teal-800"
                  disabled={!chat.relevant}
                  checked={selected.includes(chat.chat_id)}
                  onChange={(event) => setSelected(event.target.checked
                    ? [...selected, chat.chat_id]
                    : selected.filter((id) => id !== chat.chat_id))}
                />
                <span className="min-w-0 break-words">
                  {chat.chat_title || "Untitled conversation"}
                  <span className="block text-sm text-stone-700">
                    {chat.relevant ? "Health-relevant" : "Marked unrelated"}
                  </span>
                </span>
              </label>
            ))}
          </fieldset>
          <div className="mt-4 flex flex-wrap gap-3">
            <button className="primary" disabled={busy || !selected.length}>Generate summary</button>
            <button value="interactive" disabled={busy || !selected.length}>Start follow-up chat</button>
            <button type="button" disabled={busy} onClick={() => { setError(""); setReview(undefined); }}>
              Add different conversations
            </button>
          </div>
        </form>
      ) : (
        <>
        <form onSubmit={openSummary} className="workspace-panel mb-5 max-w-2xl space-y-3">
          <label className="block font-medium">Saved session ID
            <input name="sessionId" className="block w-full rounded border border-stone-500 p-2" required />
          </label>
          <button className="primary" disabled={busy}>Open saved summary</button>
        </form>
        <form onSubmit={intake} className="workspace-panel max-w-2xl">
          <fieldset disabled={busy} className="space-y-4">
            <legend className="font-semibold">Input method</legend>
            <div className="flex flex-wrap gap-4">
              <label><input type="radio" name="mode" value="upload" checked={mode === "upload"} onChange={() => { setMode("upload"); setError(""); }} /> Upload export</label>
              <label><input type="radio" name="mode" value="paste" checked={mode === "paste"} onChange={() => { setMode("paste"); setError(""); }} /> Paste text</label>
            </div>
            {mode === "upload" ? (
              <div>
                <label htmlFor="file" className="block font-medium">Conversation export</label>
                <p id="formats" className="mb-2 text-sm text-stone-700">ChatGPT ZIP or Claude conversations.json</p>
                <input id="file" type="file" name="file" aria-describedby="formats" accept=".zip,.json" required
                  className="max-w-full file:mr-3 file:rounded file:border file:border-stone-400 file:bg-stone-100 file:px-3 file:py-2" />
              </div>
            ) : (
              <>
                <div>
                  <label htmlFor="text" className="block font-medium">Conversation text</label>
                  <textarea id="text" name="text" rows={7} required className="w-full rounded border border-stone-500 p-2" />
                </div>
                <div>
                  <label htmlFor="date" className="block font-medium">Conversation date (optional)</label>
                  <input id="date" name="date" type="date" className="rounded border border-stone-500 p-2" />
                </div>
              </>
            )}
            <button className="primary">Review conversations</button>
          </fieldset>
        </form>
        </>
      )}
    </main>
  );
}
