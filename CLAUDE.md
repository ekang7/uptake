# CLAUDE.md — standing instructions for agents working on Uptake

Read this every session. Then read `docs/SPEC.md` (what we're building) and `docs/PLAN.md` (what to build next).

## How to work
1. A milestone is done only when its acceptance criteria pass: tests green, eval script runs, demo command works. Then check it off in PLAN.md.
2. Log every non-obvious decision (library choice, schema change, prompt change) in `docs/DECISIONS.md` with a one-line rationale.
3. Milestones with no dependency between them run in parallel, each in its own git worktree (see `Depends on:` in PLAN.md).

## Hard rules
- **No real patient data, ever.** Use only the synthetic fixtures in `fixtures/` or data you generate. Never commit anything that looks like real PHI.
- **Every extracted clinical fact must have provenance.** It has to point to the source message id(s) and the exact quoted span. A fact without evidence is a bug.
- **Patient-asserted vs. AI-suggested.** Something a chatbot *suggested* ("this could be migraine") is not something the patient *has*. Keep `asserted_by` correct.
- **Subject attribution.** Symptoms discussed for a parent, child, or hypothetical are not the patient's own. Keep `subject` correct.
- **Never diagnose or recommend treatment.** The system collects and organizes. Assessment and Plan stay empty for the clinician. Patient questions, goals, and AI-suggested conditions go in the Patient notes section (SPEC §3[G]).
- **Red-flag screening runs on every patient message** in selected conversations and on every new message, before any agent. Deselected conversations are not screened. See SPEC §3[B].
- **All LLM inputs and outputs go through typed schemas** (Pydantic). No free-text parsing of model output.
- **Prompts live in `prompts/*.md`**, one file per agent or LLM-backed classifier, versioned in git. They are never inlined in code.
- **The intake form is data, not code.** `schemas/intake_form.yaml` is the single source of truth for intake fields and which ones are `clinician_only`. The completeness checker reads it.

## Conventions
- Backend: Python 3.12, FastAPI, Pydantic v2, pytest. Frontend: Next.js (TypeScript, App Router), Tailwind.
- Database: hosted Supabase only. No local Postgres, no migrations.
- Local dev: `docker compose up` runs the backend and frontend.
- Config: `pydantic-settings`. `backend/app/config.py` defines `Settings`, read from environment variables / `.env`. `.env.example` is committed; `.env` is not.
- LLM: Anthropic API via the official Python SDK. Model names are per-agent fields in `Settings`, never hardcoded.
- Every agent is a plain function: `run_<agent>(input: InModel) -> OutModel`. The orchestrator calls these functions. Agents never call each other directly.
- Every agent call is logged with prompt version, model, input hash, output, latency, and token counts (to `runs/` locally).
- Test LLM-dependent code two ways: unit tests with recorded responses (fast, deterministic), and `make eval` against live models (slow, scored).

