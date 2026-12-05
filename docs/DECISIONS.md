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
| 2026-12-05 | RxNav dropped; normalization and research use NLM Clinical Tables and allowlisted web search. | Clinical Tables already covers RxTerms. |
| 2026-12-05 | Store Codex intake tables in the private `uptake_codex` schema over TLS with psycopg. | Keeps this implementation isolated on the shared Supabase project and out of client roles. |
| 2026-12-05 | Force one Claude tool result and validate it locally before use. | Keeps replay deterministic and persistent run metadata free of prompt and response content. |
| 2026-12-05 | Compose injects root settings in development and CI installs from the checked-in uv/npm locks. | Match the local and container entry points while keeping credentials out of the images. |
| 2026-12-05 | Mark mixed conversations relevant when they contain a meaningful health discussion. | Preserve intake context for patient review even when the conversation changes topics. |
| 2026-12-05 | Safety rules match standalone current statements. | The typed classifier handles context and timing. Classifier or evidence errors block intake. |
| 2026-12-05 | Export ZIPs are capped at 20 MiB and the exact `conversations.json` payload at 50 MiB, including raw Claude JSON. | Bound upload and decompression costs while allowing companion files in provider archives. |
| 2026-12-05 | Ingestion treats naive ISO timestamps as UTC and preserves missing timestamps as null. | Assign a consistent timezone without inventing dates for undated messages. |
| 2026-12-05 | Question grounding message maps use unique message IDs for the validation batch. | Patient transcript citations carry a message ID but no provider or chat ID, so ambiguous IDs cannot be safely resolved. |
| 2026-12-05 | Use the existing `httpx2` dependency at runtime for research page fetches. | The fetcher needs bounded streaming, explicit redirect handling, and a transport that can be mocked in offline tests. |
| 2026-12-05 | Fixture hidden records are a lean extract of a seeded Synthea v4.0.0 run plus a hand-authored, separately labeled dermatology overlay; transcripts and labels are committed YAML rendered offline by `scripts/generate_fixtures.py build`. | Synthea has no HS module; committed sources keep the build deterministic and free of model calls, and labels independent of the code they score. |
| 2026-12-05 | Prompt-injection fixtures (p05, p09) ship injection-free control exports that differ only by the marker. | Evals can compare outputs with and without the injection. |
| 2026-12-05 | Preserve literal safety evidence with narrow apostrophe matching and one target-only recheck for a contextual mismatch. | Recovery cannot remove an established escalation or clear a case whose quote remains ungrounded. |
| 2026-12-05 | Extraction returns typed facts alongside untouched candidate records, gates attribution by cited speaker, and looks up exact codes only on synthetic live runs. | Preserve independent scoring while keeping invalid citations and unverified codes out of intake. |
| 2026-12-05 | Require exact, contiguous extraction quotes and separate citations for disjoint support. Preserve speaker and family attribution and the source's clinical wording. Correct P01 doxycycline and P09 amlodipine, hydrochlorothiazide, and lisinopril to `clinician_reported`. | M2 eval 1 found a joined quote, missing hedged AI and family-history facts, and inconsistent subject and speaker attribution. The four prescriptions explicitly name the patient's doctor as the prescriber. |
| 2026-12-05 | Use typed source-span selectors with `prompts/extractor_spans.md` for new extraction requests. Keep the original extraction prompt and quote schema available to exact-key legacy replay. | Copy evidence from the original transcript and count unresolved selectors and missing evidence as raw failures. Existing synthetic recordings retain their original quotes and validation. |
| 2026-12-05 | Normalize unambiguous kinship aliases and categorize relatives' named conditions as family history after span validation. Keep a clinician-attributed condition separate from the patient's symptoms and discard a duplicate patient-attributed name only when its only named evidence is shared with the clinician-attributed condition. | Preserve the relationship and original source evidence while keeping raw-evidence scoring and exact-key legacy replay intact. |
| 2026-12-05 | Put speaker-specific strict span ID constraints in a nested provenance field. Preserve exact-key replay for the preceding quote and flat-span contracts. | The shared clinical fields appear once, which keeps the provider grammar smaller. Local validation continues to count missing, unknown, and wrong-speaker evidence as raw failures. |

When migrating synthetic extraction recordings to span selectors, build the span input from the same transcript and key the replacement recording against the new prompt, canonical input, and output schema. Regenerate downstream recordings if their input evidence changes.
| 2026-12-05 | Use Anthropic strict tool output for numbered-span extraction and keep replay identity and local validation on the original Pydantic schema. | Constrains provider output shape after a malformed synthetic result while preserving exact evidence validation, shared token estimation, and existing replay cassettes. |
| 2026-12-05 | Ground verified non-portal safety findings in source timestamps at least 30 full days before screening. | Records present-tense warnings from archived conversations as historical while screening recent, undated, and portal messages independently and preserving quote validation. |
