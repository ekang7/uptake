# Uptake — Build Plan

Work top to bottom. Each milestone must meet its acceptance criteria before the next starts. Check boxes as you go.

## M0 — Scaffolding & source-of-truth schemas
- [ ] Repo layout per SPEC §6, docker compose (Postgres, backend, frontend), Makefile (`dev`, `test`, `eval`)
- [ ] Pydantic models for every type in SPEC §3 (`models.py`)
- [ ] Pydantic loader for `schemas/intake_form.yaml` (format per SPEC §3[D])
- [ ] `schemas/red_flags.yaml` starter list
- [ ] `docs/DECISIONS.md` created
**Accept:** `make dev` boots all services; `make test` runs; the intake form loads and validates, and every `clinician_only` path resolves to a node in the form.

## M1 — Synthetic fixtures + ingestion
- [ ] Script generating 5 synthetic patients (Synthea) → synthetic ChatGPT and Claude export files spanning ≥ 3 months, including tricky cases with dermatological issues: AI-suggested diagnoses, a parent's symptoms, negations, a contradiction, one non-health conversation, one embedded prompt-injection string
- [ ] Parsers for ChatGPT export, Claude export, and pasted text → `SourceMessage[]`
- [ ] Health-relevance conversation filter
**Accept:** parsers produce correct message counts and timestamps on all fixtures (unit tests); filter excludes the non-health conversation.

## M2 — Safety screen + extraction (with evidence)
- [ ] Red-flag screener (rules + LLM), historical vs. current distinction
- [ ] Extraction agent → `ClinicalFact[]` with evidence spans; code normalization via Clinical Tables / RxNav
- [ ] Reconciliation pass (dedupe, longitudinal merge, contradictions)
- [ ] Evidence validator: every quote must literally appear in the cited message
- [ ] `make eval` v1: extraction precision/recall, hallucinated-fact rate, attribution errors
**Accept:** hallucinated-fact rate = 0 on fixtures; `subject` and `asserted_by` handled correctly in the tricky cases; red-flag emergency set at 100% recall.

## M3 — Vertical slice: outputs without follow-ups
- [ ] Summarizer → SOAP-shaped provider summary with sentence-level citations (SPEC §3[G])
- [ ] Symptom timeline table + chart
- [ ] Minimal UI: upload → pick conversations → view summary & timeline → PDF/JSON export
**Accept:** a fixture upload produces a summary in the browser where every HPI sentence links back to its source quote. O, A, P, and all `clinician_only` fields are empty (automated check).

## M4 — Completeness checker
- [ ] Layer 1 deterministic field mapping, layer 2 LLM specificity check
- [ ] Gap list shown on the provider view
**Accept:** on fixtures, the gaps found match a hand-labeled expected gap list (≥ 90% agreement).

## M5 — Research, question generation
- [ ] Tool wrappers (allowlisted web search), each with caching and tests
- [ ] Question generator (form-filling + context-enriching, cited)

## M6 — Interactive loop + portal chat
- [ ] Orchestrator state machine (SPEC §2) with batch size ≤ 5, global budget, termination rules
- [ ] Patient chat UI with structured answer widgets; native-chat entry path (no upload)
- [ ] Incremental re-extraction on answers; re-screen every message
- [ ] Simulated-patient eval: full loop end to end on all fixtures
**Accept:** simulated patients reach ≥ 90% target-field completeness (SPEC §3[D]) within budget; scorecard includes questions-to-completion.

## M7 — Provider view, exports
- [ ] Provider view (summary, timeline, gaps, contradictions, red flags, provenance)
- [ ] FHIR R4 Bundle export (optional)
**Accept:** end-to-end demo script runs from upload to approved provider summary.

## M8 — Hardening
- [ ] Prompt-injection tests from fixtures pass (agents ignore embedded instructions)
- [ ] Log PHI redaction, auth, audit log
- [ ] Eval regression gate in CI

