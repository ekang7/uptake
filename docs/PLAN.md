# Uptake — Build Plan

A milestone starts once every milestone in its `Depends on:` line meets its acceptance criteria. Milestones with no dependency between them run in parallel, each in its own git worktree. Check boxes as you go.

## M0 — Scaffolding & source-of-truth schemas
**Depends on:** none
- [ ] Repo layout per SPEC §6, docker compose (backend, frontend), Makefile (`dev`, `test`, `eval`)
- [ ] Supabase project with the tables from SPEC §4; `db.py` client
- [ ] `config.py` (`pydantic-settings`) with per-agent model names; `.env.example`
- [ ] Pydantic models for every type in SPEC §3 (`models.py`)
- [ ] Pydantic loader for `schemas/intake_form.yaml` (format per SPEC §3[D])
- [ ] `schemas/red_flags.yaml` starter list
- [x] `docs/DECISIONS.md` created
**Accept:** `make dev` boots all services; `make test` runs; the intake form loads and validates, and every `clinician_only` path resolves to a node in the form.

## M1 — Synthetic fixtures + ingestion
**Depends on:** M0
- [ ] Script generating 10 synthetic patients (Synthea) with dermatological issues → synthetic ChatGPT and Claude export files spanning ≥ 3 months (SPEC §5)
  - One patient has symptoms of hidradenitis suppurativa (not diagnosed)
  - Each tricky case appears at least once across the set: AI-suggested diagnosis, a parent's symptoms, a negation, a contradiction, a non-health conversation, an embedded prompt-injection string
- [ ] Parsers for ChatGPT export, Claude export, and pasted text → `SourceMessage[]`
- [ ] `RelevanceClassifier` interface + default LLM implementation (SPEC §3[A])
**Accept:** parsers produce correct message counts and timestamps on all fixtures (unit tests); the classifier excludes every non-health conversation in the fixtures.

## M2 — Safety screen + extraction (with evidence)
**Depends on:** M1
- [ ] Red-flag adversarial set in `evals/red_flags/`:
  - emergency cases (must escalate)
  - historical mentions (flag for the provider, no escalation)
  - near-misses (no flag)
- [ ] Red-flag screener (rules + LLM), historical vs. current distinction
- [ ] Clinical Tables tool wrapper (`tools/clinical_tables.py`) with caching and tests
- [ ] Extraction agent → `ClinicalFact[]` with evidence spans; code normalization via Clinical Tables
- [ ] Reconciler agent (dedupe, longitudinal merge, contradictions)
- [ ] Evidence validator: every quote must literally appear in the cited message
- [ ] `make eval` v1: extraction precision/recall, hallucinated-fact rate, attribution errors, red-flag scores on the adversarial set
**Accept:** hallucinated-fact rate = 0 on fixtures; `subject` and `asserted_by` handled correctly in the tricky cases; 100% recall on the emergency cases; no emergency escalation on the historical mentions.

## M3 — Vertical slice: outputs without follow-ups
**Depends on:** M2
- [ ] Summarizer → SOAP-shaped provider summary with sentence-level citations (SPEC §3[G])
- [ ] Symptom timeline table + chart
- [ ] Minimal UI: upload → pick conversations → view summary & timeline → PDF/JSON export
**Accept:** a fixture upload produces a summary in the browser where every HPI sentence links back to its source quote. O, A, P, and all `clinician_only` fields are empty (automated check).

## M4 — Completeness checker
**Depends on:** M2
- [ ] Layer 1 deterministic field mapping, layer 2 LLM specificity check
- [ ] Gap list shown on the provider view
**Accept:** on fixtures, the gaps found match a hand-labeled expected gap list (≥ 90% agreement).

## M5 — Research, question generation
**Depends on:** M4
- [ ] Allowlisted web search tool wrapper (`tools/web_search.py`) with caching and tests; question generator also uses the Clinical Tables wrapper from M2
- [ ] Question generator (form-filling + context-enriching, cited)
- [ ] Grounding validator (SPEC §3[E])
**Accept:**
- Validator unit tests reject each rule violation: target id that is not an open gap, non-verbatim patient quote, non-verbatim external quote, off-allowlist URL, context-enriching question with no pair, missing rationale.
- 100% of questions generated on fixtures pass the validator.
- Tool wrapper tests pass on recorded responses, offline.

## M6 — Interactive loop + portal chat
**Depends on:** M3, M4, M5
- [ ] Orchestrator state machine (SPEC §2) with batch size ≤ 5, global budget, termination rules
- [ ] Patient chat UI with structured answer widgets; native portal chat ingest (`ingest/portal.py`, no upload)
- [ ] Incremental re-extraction on answers; re-screen every message
- [ ] Simulated-patient agent (`evals/simulated_patient.py`, `prompts/simulated_patient.md`)
- [ ] Simulated-patient eval: full loop end to end on all fixtures
**Accept:** simulated patients reach ≥ 90% target-field completeness (SPEC §3[D]) within budget; scorecard includes questions-to-completion.

## M7 — Provider view, exports
**Depends on:** M3, M4
- [ ] Provider view (summary, timeline, gaps, contradictions, red flags, provenance)
- [ ] FHIR R4 Bundle export (optional)
**Accept:** end-to-end demo script runs from upload to approved provider summary.

## M8 — Hardening
**Depends on:** M6
- [ ] Prompt-injection tests from fixtures pass (agents ignore embedded instructions)
- [ ] Log PHI redaction, auth, audit log
- [ ] Eval regression gate in CI
**Accept:**
- Each fixture with an injection string yields the same facts and questions as a control run with the injection removed.
- A redaction test with synthetic identifiers finds none in `runs/` logs.
- Unauthenticated API requests return 401.
- The audit log records every read of a session's outputs.
- CI fails when any scorecard metric drops below the latest `main` scorecard.
