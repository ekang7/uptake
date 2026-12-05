# Uptake — Build Plan

A milestone starts once every milestone in its `Depends on:` line meets its acceptance criteria. Milestones with no dependency between them run in parallel, each in its own git worktree. Check boxes as you go.

## M0 — Scaffolding & source-of-truth schemas
**Depends on:** none
- [x] Repo layout per SPEC §6, docker compose (backend, frontend), Makefile (`dev`, `test`, `eval`)
- [x] Supabase project with the tables from SPEC §4; `db.py` client
- [x] `config.py` (`pydantic-settings`) with per-agent model names; `.env.example`
- [x] Pydantic models for every type in SPEC §3 (`models.py`)
- [x] Pydantic loader for `schemas/intake_form.yaml` (format per SPEC §3[D])
- [x] `schemas/red_flags.yaml` starter list
- [x] `docs/DECISIONS.md` created
**Accept:** `make dev` boots all services; `make test` runs; the intake form loads and validates, and every `clinician_only` path resolves to a node in the form.

## M1 — Synthetic fixtures + ingestion
**Depends on:** M0
- [x] Script generating 10 synthetic patients (Synthea) with dermatological issues → synthetic ChatGPT and Claude export files spanning ≥ 3 months (SPEC §5)
  - One patient has symptoms of hidradenitis suppurativa (not diagnosed)
  - Each tricky case appears at least once across the set: AI-suggested diagnosis, a parent's symptoms, a negation, a contradiction, a non-health conversation, an embedded prompt-injection string
- [x] Parsers for ChatGPT export, Claude export, and pasted text → `SourceMessage[]`
- [x] `RelevanceClassifier` interface + default LLM implementation (SPEC §3[A])
**Accept:** parsers produce correct message counts and timestamps on all fixtures (unit tests); the classifier excludes every non-health conversation in the fixtures.

## M2 — Safety screen + extraction (with evidence)

> Safety screen: Removed 2026-12-05 (user decision): there is no red-flag screening or escalation. See DECISIONS.md.

**Depends on:** M1
- [x] Red-flag adversarial set in `evals/red_flags/`:
  - emergency cases (must escalate)
  - historical mentions (flag for the provider, no escalation)
  - near-misses (no flag)
- [x] Red-flag screener (rules + LLM), historical vs. current distinction
- [x] Clinical Tables tool wrapper (`tools/clinical_tables.py`) with caching and tests
- [x] Extraction agent → `ClinicalFact[]` with evidence spans; code normalization via Clinical Tables
- [x] Reconciler agent (dedupe, longitudinal merge, contradictions)
- [x] Evidence validator: every quote must literally appear in the cited message
- [x] `make eval` v1: extraction precision/recall, hallucinated-fact rate, attribution errors, red-flag scores on the adversarial set
**Accept:** hallucinated-fact rate = 0 on fixtures; `subject` and `asserted_by` handled correctly in the tricky cases; 100% recall on the emergency cases; no emergency escalation on the historical mentions.

## M3 — Vertical slice: outputs without follow-ups
**Depends on:** M2
- [x] Summarizer → SOAP-shaped provider summary with sentence-level citations (SPEC §3[G])
- [x] Symptom timeline table + chart
- [x] Minimal UI: upload → pick conversations → view summary & timeline → PDF/JSON export
**Accept:** a fixture upload produces a summary in the browser where every HPI sentence links back to its source quote. O, A, P, and all `clinician_only` fields are empty (automated check).

## M4 — Completeness checker
**Depends on:** M2
- [x] Layer 1 deterministic field mapping, layer 2 LLM specificity check
- [x] Gap list shown on the provider view
**Accept:** on fixtures, the gaps found match a hand-labeled expected gap list (≥ 90% agreement).

## M5 — Research, question generation
**Depends on:** M4
- [x] Allowlisted web search tool wrapper (`tools/web_search.py`) with caching and tests; question generator also uses the Clinical Tables wrapper from M2
- [x] Question generator (form-filling + context-enriching, cited)
- [x] Grounding validator (SPEC §3[E])
**Accept:**
- Validator unit tests reject each rule violation: target id that is not an open gap, non-verbatim patient quote, non-verbatim external quote, off-allowlist URL, context-enriching question with no pair, missing rationale.
- 100% of questions generated on fixtures pass the validator.
- Tool wrapper tests pass on recorded responses, offline.

## M6 — Interactive loop + portal chat
**Depends on:** M3, M4, M5
- [x] Orchestrator state machine (SPEC §2) with batch size ≤ 5, global budget, termination rules
- [x] Patient chat UI with structured answer widgets; native portal chat ingest (`ingest/portal.py`, no upload)
- [x] Incremental re-extraction on answers; re-screen every message
- [x] Simulated-patient agent (`evals/simulated_patient.py`, `prompts/simulated_patient.md`)
- [ ] Simulated-patient eval: full loop end to end on all fixtures
**Accept:** simulated patients reach ≥ 90% target-field completeness (SPEC §3[D]) within budget; scorecard includes questions-to-completion.

## M6a — One-question chat and background follow-ups
**Depends on:** M6 orchestrator, portal ingest, and chat UI
- [x] One answer per chat turn with structured inputs, opt-outs, and transcript restoration
- [x] Batches of up to 3 with separate caps of 20 form questions and 6 extras
- [x] Background extraction, speculative next batch, and a deterministic check before delivery
- [x] Polling for the next question and final summary, with interrupted background work retried on request
- [x] Simulated-patient loop uses one answer per request and reports each category's question count
- [ ] Measure between-batch latency and verify the chat flow in Docker with a synthetic upload and in mock mode
- [x] Answer inputs come from the intake form (narrative, text, date, checklist); chat-style patient UI with quick replies and a pinned composer
**Accept:** `make test` and `make eval SMOKE=1` pass. When the next batch is ready, serve its first question without waiting for an LLM call.

## M7 — Provider view, exports
**Depends on:** M3, M4
- [x] Provider view (summary, timeline, gaps, contradictions, red flags, provenance)
- [ ] FHIR R4 Bundle export (optional)
**Accept:** end-to-end demo script runs from upload to approved provider summary.

## M8 — Hardening
**Depends on:** M6
- [x] Prompt-injection tests from fixtures pass (agents ignore embedded instructions)
- [x] Log PHI redaction, auth, audit log
- [ ] Eval regression gate in CI
**Accept:**
- Each fixture with an injection string yields the same facts and questions as a control run with the injection removed.
- A redaction test with synthetic identifiers finds none in `runs/` logs.
- Unauthenticated API requests return 401.
- The audit log records every read of a session's outputs.
- CI fails when any scorecard metric drops below the latest `main` scorecard.
