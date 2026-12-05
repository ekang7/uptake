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
| 2026-12-05 | A current emergency ends the intake; a rule hit the LLM calls "none" becomes a provider flag, never silent. | Rules stay a backstop without false emergency screens (near-miss provider flags 14/35, emergencies 35/35). |
| 2026-12-05 | Red-flag rules alone escalate only a whole "I/my <rule> right now" message within 7 days (UTC); otherwise the LLM decides. | Avoid escalating on stripped context or stale timestamps. |
| 2026-12-05 | Extractor assigns `field_ids` to each fact, validated against the form; no static category map. | A category cannot pick between nail, scalp and rash fields. |
| 2026-12-05 | Assistant-only evidence forces `asserted_by=ai_suggestion`; AI suggestions map only to patient notes. | Never present an AI guess as the patient's condition. |
| 2026-12-05 | HPI text is rendered from cited quotes; the model only selects and orders fact ids. | An HPI sentence cannot assert more than its citations. |
| 2026-12-05 | Relatives' facts (`family:*`) appear only in subjective family history, labelled with the relative. | Family history is a target field; the rest of S stays self-only. |
| 2026-12-05 | LLM structured output uses a final-answer tool with tool_choice=auto and retries; web search uses Haiku with a forced tool. | Sonnet/Opus 5.5 reject forced tool_choice. |
| 2026-12-05 | Web search: Anthropic server search supplies URLs; pages are fetched directly and kept per run for quote checks. | Server results are encrypted; quotes must be verifiable. |
| 2026-12-05 | Spend cap: shared ledger at ~/.local/state/uptake-claude/spend.json, $100, enforced in llm.py. | One cap across all worktrees. |
| 2026-12-05 | Tables live in Postgres schema `claude` as (id, session_id, data jsonb). | Separate from the parallel Codex build; models stay in code. |
| 2026-12-05 | Clinical Tables: conditions return NLM ids and ICD-10-CM, RxTerms RxCUI; medications not yet coded by the extractor. | API limits; follow-up. |
| 2026-12-05 | Paste parser keeps labelled assistant turns. | Needed to attribute AI suggestions. |
| 2026-12-05 | FHIR export and the CI eval regression gate dropped for v1. | Non-goal / no baseline branch. |
| 2026-12-05 | No patient profile in the API yet: name/dob/age_sex are not asked and the search PHI guard has no identifiers to check. | Known gap; follow-up. |
| 2026-12-05 | Safety screens (per message) and web-search page fetches (per URL) run in thread pools; tool calls and other agents stay sequential. | Only embarrassingly parallel steps; ~4 s and up to ~15 s saved per round. Screen: any emergency keeps failures from raising, regardless of order. |
| 2026-12-05 | SupabaseRepo keeps one autocommit connection per request (closed by the get_repo dependency) instead of one per operation. | ~120 ms -> ~20 ms per DB op, ~40-60 ops per round. Autocommit keeps per-operation commits so work before a failure stays saved. No pool dependency: the container venv is baked at build time. |
| 2026-12-05 | Tool calls within one model turn and per-chat relevance classification now also run in thread pools (supersedes "tool calls stay sequential"); the extractor stays sequential. | Independent calls. The extractor dedupes each chat against facts from earlier chats. The clinical_tables cache write is atomic now, so parallel lookups of the same term are safe. |
| 2026-12-05 | Prompt caching: an explicit breakpoint on the system prompt for every call, plus top-level automatic caching only when the agent has tools. | The system prompt and tool definitions are the same on every call of an agent. Single-turn calls would pay the 1.25x write for nothing. On the smoke eval, question_gen at 2-3 turns roughly breaks even on cost; it saves more as turns grow. |
| 2026-12-05 | Red-flag screening disabled: both pipeline.screen calls in orchestrator.py are commented out, so no safety calls, no flags and no escalation. Screening tests are skipped. Overrides the CLAUDE.md hard rule. | User decision after the safety model escalated routine eczema oozing as sepsis/cellulitis. Re-enable by uncommenting the two calls and removing the skips. |
| 2026-12-05 | Red-flag screening deleted, not just disabled: safety agent, prompt, rules, escalation message, red-flag eval, ESCALATED state, red_flags/escalation API fields and the escalation screen. SCREENED state renamed SELECTED. Stored Supabase rows migrated (state renamed; ESCALATED sessions resumed; red_flags keys dropped). CLAUDE.md hard rule removed. Supersedes the "disabled" entry above. | User decision after false-positive escalations on routine eczema symptoms. |
| 2026-12-05 | Answer messages and answers are stored under question-keyed row ids and overwritten on retry (`_put`). | Writes are autocommit with no transaction: a batch that failed half-saved made every retry hit a duplicate id, locking the session. The retry's content wins. |
| 2026-12-05 | A contradictory gap whose field the patient has answered stays in the gap list but is not asked again. | The reconciler can keep the contradiction after the answer, so the loop re-asked it reworded. The clinician still sees it. Limit: a contradiction the answer itself creates is never put to the patient. |
| 2026-12-05 | Tests default to `UPTAKE_LLM_MODE=replay` (`backend/tests/conftest.py`). | A bare `pytest` made live, paid calls. |
| 2026-12-05 | Extraction precision is unchanged; the scorecard adds why unmatched facts missed (unlabelled patient question / labelled quote under another name or category / other). | Labels list only scripted sentences, while the extractor records every patient question by design; the breakdown makes 0.43 readable without loosening the metric. |
| 2026-12-05 | A `history_update` question cites at least one dated patient message in `history_evidence`. The provider can follow each quote to its original message. | Checking whether a past symptom or treatment still applies depends on the patient's own account. |
| 2026-12-05 | Generate the next batch while the current batch is open, then check it against committed facts and answers before delivery. | Removes generation from the wait between batches when the next batch is ready. Some speculative questions become stale and are discarded. |
| 2026-12-05 | Poll the questions endpoint with the bearer token, including while the final summary renders. | Native EventSource cannot send the Authorization header. |
| 2026-12-05 | Serialize each session's background work in a small per-process executor. | One server worker suffices for the demo. Multiple server workers require a durable queue and database locks. |
