"use client";
import { Fragment, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import * as api from "@/lib/api";
import type {
  AnswerSubmission, ConversationInfo, QuestionBatch, SummaryResponse, UploadRequest,
} from "@/lib/types";
import {
  AnswerBar, answerText, ArrowUp, Assistant, Composer, FileCard, FileIcon, Hint, Mark, NewChat, Reveal, Typing, User,
} from "./Chat";
import { Picker } from "./Picker";
import { PlainSummary } from "./PlainSummary";
import { EXPORT_LABEL, Upload } from "./Upload";

// Only the id is kept, per tab, so another tab cannot replace this one's intake; everything else is re-read from the API.
const SESSION_KEY = "uptake.session";

type Step =
  | { name: "upload" }
  | { name: "restore"; sessionId: string }
  | { name: "pick"; sessionId: string; conversations: ConversationInfo[] }
  | { name: "questions"; batch: QuestionBatch }
  | { name: "summary"; history: QuestionBatch["history"]; data: SummaryResponse };

// The turns before the first question live only in this tab; a restored intake starts at the questions.
type Turn =
  | { role: "user"; text: string; file?: { name: string; bytes: number; label: string } }
  | { role: "assistant"; text: string; picker?: boolean };

async function next(sessionId: string): Promise<Step> {
  const batch = await api.getQuestions(sessionId);
  if (batch.state === "RENDERED") {
    return { name: "summary", history: batch.history, data: await api.getSummary(sessionId) };
  }
  if (batch.questions.length || batch.working || batch.state === "COMPLETE") return { name: "questions", batch };
  if (batch.state === "INGESTED") {
    const { conversations } = await api.getConversations(sessionId);
    return { name: "pick", sessionId, conversations };
  }
  throw new Error("The intake has not finished");
}

const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

function found(conversations: ConversationInfo[]): string {
  const health = conversations.filter((c) => c.health_relevant).length;
  const intro = `I found ${plural(conversations.length, "conversation")}.`;
  if (!health) return `${intro} None of them look health-related, so tick any you’d like me to read.`;
  return `${intro} ${health === conversations.length ? "They all look" : `${health} look`} health-related, so I’ve ticked ${
    health === 1 ? "it" : "those"}. Untick anything you’d rather keep private.`;
}

/** Demo only: the clinician's side of the same intake, reachable from the patient chat. */
function ProviderLinks({ sessionId, onError }: { sessionId: string; onError: (message: string) => void }) {
  const [opening, setOpening] = useState(false);
  const link = "inline-flex items-center gap-1.5 rounded-full border border-stone-300 bg-white px-3.5 py-1.5 font-medium transition hover:border-teal-600 hover:text-teal-800 disabled:opacity-50 dark:border-stone-600 dark:bg-stone-800 dark:hover:text-teal-300";
  return (
    <div className="mt-3 flex flex-wrap items-center gap-2 rounded-2xl border border-dashed border-stone-300 px-4 py-3 text-sm dark:border-stone-600">
      <span className="mr-auto text-stone-500">Demo: what your clinician receives</span>
      <button type="button" className={link} disabled={api.MOCK || opening}
        title={api.MOCK ? "Not available in mock mode" : undefined}
        onClick={() => {
          setOpening(true);
          api.openPdf(sessionId)
            .catch((e: Error) => onError(`${e.message}. The provider form could not be opened.`))
            .finally(() => setOpening(false));
        }}>
        <FileIcon /> {opening ? "Opening…" : "Provider form (PDF)"}
      </button>
      <a className={link} href={`/provider/${encodeURIComponent(sessionId)}`} target="_blank" rel="noreferrer">
        Provider view
      </a>
    </div>
  );
}

export function PatientFlow() {
  const [step, setStep] = useState<Step>({ name: "upload" });
  const [intro, setIntro] = useState<Turn[]>([]);
  const [pending, setPending] = useState<AnswerSubmission | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  // Bumped by every run and by reset, so a request the user walked away from cannot change the page.
  const generation = useRef(0);

  const run = async (action: () => Promise<Step>) => {
    const mine = ++generation.current;
    setBusy(true);
    setError("");
    try {
      const step = await action();
      if (mine === generation.current) setStep(step);
    } catch (e) {
      if (mine === generation.current) {
        const status = e instanceof api.ApiError ? e.status : 0;
        setError(status === 422 ? "That doesn’t look like a ChatGPT or Claude export. Please try another file."
          : status === 413 ? "That file is too large."
          : `${e instanceof Error ? e.message : "Something went wrong"}. Please try again.`);
      }
    } finally {
      if (mine === generation.current) {
        setBusy(false);
        setPending(null);
      }
    }
  };

  // Always available after the upload step, even mid-request: a new intake never needs a restart.
  const reset = () => {
    generation.current++;
    sessionStorage.removeItem(SESSION_KEY);
    setBusy(false);
    setError("");
    setPending(null);
    setIntro([]);
    setStep({ name: "upload" });
  };

  const restore = (id: string) => {
    setStep({ name: "restore", sessionId: id }); // stays, with a retry button, if the read fails
    void run(() => next(id).catch((err) => {
      if (!(err instanceof api.ApiError && err.status === 404)) throw err;
      sessionStorage.removeItem(SESSION_KEY);
      return { name: "upload" };
    }));
  };

  const restored = useRef(false);
  useEffect(() => {
    // Deferred so the effect itself sets no state.
    queueMicrotask(() => {
      const id = sessionStorage.getItem(SESSION_KEY);
      if (restored.current) return;
      restored.current = true; // once per page load; development mode runs effects twice
      if (id && !api.MOCK) restore(id);
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once per page load
  }, []);

  useEffect(() => {
    if (step.name !== "questions" || step.batch.questions.length || busy) return;
    const sessionId = step.batch.session_id;
    const mine = generation.current;
    let cancelled = false;
    async function poll() {
      try {
        const update = await next(sessionId);
        if (cancelled || mine !== generation.current) return;
        setStep(update);
        setError("");
      } catch {
        if (cancelled || mine !== generation.current) return;
        setError("Couldn’t refresh the intake. Retrying…");
        timer = window.setTimeout(poll, 1000);
      }
    }
    let timer = window.setTimeout(poll, 1000);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [step, busy]);

  const upload = (req: UploadRequest, file?: File) => run(async () => {
    const { session_id } = await api.upload(req, file);
    sessionStorage.setItem(SESSION_KEY, session_id);
    const { conversations } = await api.getConversations(session_id);
    const mine: Turn = file
      ? { role: "user", text: "", file: { name: file.name, bytes: file.size, label: EXPORT_LABEL[req.source as "chatgpt"] } }
      : { role: "user", text: req.pasted_text ?? "" };
    if (req.source === "paste") {
      // One pasted conversation: there is nothing to choose.
      setIntro([mine]);
      await api.setSelection(session_id, { chat_ids: conversations.map((c) => c.chat_id) });
      return next(session_id);
    }
    setIntro([mine, { role: "assistant", text: found(conversations), picker: true }]);
    return { name: "pick", sessionId: session_id, conversations };
  });

  const pick = (sessionId: string, chatIds: string[]) => {
    setIntro((turns) => [...turns, { role: "user", text: `Use ${plural(chatIds.length, "conversation")}` }]);
    return run(async () => {
      await api.setSelection(sessionId, { chat_ids: chatIds });
      return next(sessionId);
    });
  };

  const answer = (batch: QuestionBatch, submission: AnswerSubmission) => {
    setPending(submission);
    return run(async () => {
      const { state } = await api.postAnswers(batch.session_id, { answers: [submission] });
      if (state === "COMPLETE" || state === "RENDERED") {
        return { name: "questions", batch: {
          ...batch, state: "COMPLETE", questions: [], remaining_in_batch: 0, working: true,
          history: [...batch.history, { question: batch.questions[0].text, answer: submission }],
        } };
      }
      return next(batch.session_id);
    });
  };

  // --- The thread ---

  const history = step.name === "questions" ? step.batch.history : step.name === "summary" ? step.history : [];
  const current = step.name === "questions" && !pending ? step.batch.questions[0] : undefined;
  const asking = step.name === "questions" ? step.batch.questions[0] : undefined;
  const done = step.name === "questions" && step.batch.state === "COMPLETE";
  const waiting = step.name === "restore" || (step.name === "questions" && (!asking || !!pending));

  const thread: ReactNode[] = intro.map((turn, i) => turn.role === "user" ? (
    turn.file ? (
      <li key={i} className="flex justify-end motion-safe:animate-rise">
        <span className="sr-only">You attached: </span>
        <FileCard name={turn.file.name} bytes={turn.file.bytes} label={turn.file.label} />
      </li>
    ) : <User key={i}><span className="line-clamp-6">{turn.text}</span></User>
  ) : (
    <Assistant key={i}>
      <p>{turn.text}</p>
      {turn.picker && step.name === "pick" && (
        <Picker conversations={step.conversations} busy={busy} onSubmit={(ids) => pick(step.sessionId, ids)} />
      )}
    </Assistant>
  ));
  if (step.name === "questions" || step.name === "summary") {
    thread.push(
      <Assistant key="hello">
        Thanks, I’ve read through your conversations. I have a few questions to fill in what your dermatologist
        needs. Skip anything you’d rather not answer.
      </Assistant>,
      ...history.map((turn, i) => (
        <Fragment key={`h${i}`}>
          <Assistant>{turn.question}</Assistant>
          <User>{answerText(turn.answer)}</User>
        </Fragment>
      )),
    );
  }
  if (asking) thread.push(<Assistant key={asking.id} id={asking.id}><Reveal text={asking.text} /></Assistant>);
  if (pending) thread.push(<User key="pending">{answerText(pending)}</User>);
  if (done || step.name === "summary") {
    thread.push(<Assistant key="done">That’s everything I need. Thank you!</Assistant>);
  }
  if (waiting) {
    const label = step.name === "restore" ? "Loading your intake…"
      : done ? "Writing your summary…"
      : !history.length && !pending ? "Reading your conversations…" : undefined;
    thread.push(<Typing key="typing" label={label} />);
  }
  if (step.name === "summary") {
    thread.push(
      <Assistant key="summary">
        <p>Here’s what I’ll share with your clinician before your visit:</p>
        <PlainSummary {...step.data} />
        <ProviderLinks sessionId={step.data.session_id} onError={setError} />
      </Assistant>,
    );
  }

  // --- Scrolling: follow new messages, and offer a way back down after scrolling up ---

  const scroller = useRef<HTMLDivElement>(null);
  const [away, setAway] = useState(false);
  const toBottom = (behavior: ScrollBehavior = "smooth") =>
    scroller.current?.scrollTo({ top: scroller.current.scrollHeight, behavior });
  const latest = `${step.name}|${intro.length}|${history.length}|${asking?.id}|${!!pending}|${error}`;
  useLayoutEffect(() => { toBottom(); }, [latest]);

  let composer: ReactNode;
  if (step.name === "questions" && current) {
    composer = <AnswerBar key={current.id} q={current} busy={busy} onSubmit={(a) => answer(step.batch, a)} />;
  } else {
    const hint = step.name === "pick" ? "Choose your conversations above"
      : step.name === "summary" ? "Your intake is complete"
      : "One moment…";
    composer = <Composer canSend={false} busy={busy && step.name !== "pick"} onSend={() => {}}><Hint>{hint}</Hint></Composer>;
  }

  return (
    <div className="flex h-dvh flex-col">
      <header className="flex h-14 shrink-0 items-center justify-between px-4">
        <div className="flex items-center gap-2.5">
          <Mark size={26} />
          <span className="font-semibold tracking-tight">Uptake</span>
          <span className="hidden text-sm text-stone-400 sm:inline">Dermatology pre-visit</span>
        </div>
        {step.name !== "upload" && (
          <button type="button" onClick={reset}
            className="flex items-center gap-2 rounded-full px-3 py-1.5 text-sm text-stone-600 transition hover:bg-stone-100 hover:text-stone-900 dark:text-stone-300 dark:hover:bg-stone-800">
            <NewChat /> New intake
          </button>
        )}
      </header>

      {step.name === "upload" ? (
        <>
          <Upload busy={busy} onUpload={upload} />
          {error && <p role="alert" className="pb-2 text-center text-sm text-rose-700 dark:text-rose-400">{error}</p>}
        </>
      ) : (
        <>
          <div ref={scroller} className="flex-1 overflow-y-auto"
            onScroll={(e) => {
              const el = e.currentTarget;
              setAway(el.scrollHeight - el.scrollTop - el.clientHeight > 240);
            }}>
            <ol role="log" aria-label="Conversation with Uptake" className="mx-auto max-w-3xl space-y-7 px-4 pt-6 pb-10">
              {thread}
            </ol>
          </div>
          <div className="relative shrink-0 px-4">
            <div aria-hidden className="pointer-events-none absolute inset-x-0 -top-10 h-10 bg-gradient-to-t from-background" />
            {away && (
              <button type="button" aria-label="Jump to latest" onClick={() => toBottom()}
                className="absolute -top-14 left-1/2 grid size-9 -translate-x-1/2 rotate-180 place-items-center rounded-full border border-stone-200 bg-white text-stone-600 shadow-md transition hover:text-stone-900 motion-safe:animate-rise dark:border-stone-700 dark:bg-stone-800 dark:text-stone-300">
                <ArrowUp />
              </button>
            )}
            <div className="mx-auto max-w-3xl">
              {error && (
                <div role="alert" className="mb-3 flex items-center justify-between gap-3 rounded-2xl border border-rose-200 bg-rose-50 px-4 py-2.5 text-sm text-rose-800 dark:border-rose-900 dark:bg-rose-950 dark:text-rose-200">
                  {error}
                  {step.name === "restore" && !busy && (
                    <button type="button" onClick={() => restore(step.sessionId)} className="font-medium underline">Try again</button>
                  )}
                </div>
              )}
              {composer}
            </div>
          </div>
        </>
      )}
      <p className="px-4 pt-2 pb-3 text-center text-xs text-stone-500">
        Uptake organizes your history for your clinician. It doesn’t diagnose or give medical advice.
      </p>
    </div>
  );
}
