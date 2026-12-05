# Decisions

One line per decision: what, and why.

| Date | Decision | Rationale |
|---|---|---|
| 2026-12-05 | Hosted Supabase is the only database; no local Postgres, no migrations. | One shared source of truth; no drift between environments. |
| 2026-12-05 | Config via `pydantic-settings` (`backend/app/config.py`, env / `.env`). | Idiomatic for FastAPI + Pydantic v2; model names stay out of code. |
| 2026-12-05 | `intake_form.yaml` marks clinician-filled fields with a top-level `clinician_only` list of dotted paths. | Leaves the form tree unchanged; handles mixed sections at field level. |
| 2026-12-05 | Billing considerations (E/M, procedure, ICD-10 codes) removed from the intake form. | Billing codes for reimbursement are a v1 non-goal. |
| 2026-12-05 | O, A, P render blank; patient questions/goals, AI-suggested conditions, and patient-reported measurements go in a separate Patient notes section. | Never diagnose; keep clinician sections clean. |
| 2026-12-05 | Reconciliation is an LLM agent (`agents/reconciler.py`, `prompts/reconciler.md`). | Merging synonymous facts needs language understanding. |
| 2026-12-05 | Health relevance is a swappable `RelevanceClassifier`, not an agent; default is one LLM call. | It is a binary classification; the implementation may change. |
| 2026-12-05 | Red-flag screening skips deselected conversations. | The patient excluded them from processing. |
| 2026-12-05 | Question grounding: context-enriching questions cite ≥ 1 (patient quote, external source) pair; form-filling questions target open gaps; a deterministic validator enforces both. | Form-filling questions often have nothing to cite; tying them to open gaps keeps the rule from being gamed. |
| 2026-12-05 | 10 synthetic fixture patients, one with undiagnosed hidradenitis suppurativa, ChatGPT + Claude exports, tricky cases spread across the set. | Covers both export formats and every acceptance check that needs a tricky case. |
| 2026-12-05 | A current emergency ends the intake (`ESCALATED`); historical mentions are flagged for the provider and the intake continues. | One unambiguous safety rule for the screener and the orchestrator. |
| 2026-12-05 | ChatGPT parser keeps only the active branch (`current_node` → root). | Edited and regenerated branches would add stale facts and false contradictions. |
| 2026-12-05 | Web search queries carry clinical terms only; the wrapper rejects patient identifiers. | Queries go to a third-party search provider. |
| 2026-12-05 | RxNav dropped; normalization and research use NLM Clinical Tables and allowlisted web search. | Clinical Tables already covers RxTerms. |
