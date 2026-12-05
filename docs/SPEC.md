# Uptake — Product & Architecture Spec

## 1. Thesis
More and more, people use consumer LLMs (ChatGPT, Claude, etc.) to talk about their health: they explore symptoms, research conditions, and look for providers. These transcripts hold a lot of clinical context, often longitudinal, because messages are timestamped across weeks or months. But that context is unstructured and scattered across chats, and the clinician never sees it. Uptake extracts that context, asks pointed follow-up questions, and gives the provider a structured pre-visit summary.

**Users**
- *Patient*: a health companion that remembers their history, helps them prepare for visits, and explains things.
- *Provider*: a structured pre-visit intake (SOAP-style subjective + symptom timeline) that saves scribe and clinician time.

**Non-goals (v1):** diagnosis, treatment advice, triage beyond red-flag escalation, EHR write-back, billing codes for reimbursement.

## 2. End-to-end flow
```
[A] Ingest
  ↓
[B] Safety screen
  ↓
[C] Extract facts
  ↓
[D] Completeness check
  ├─ gaps → [E] Research + generate questions
  │                              ↓
  │                      [F] Patient answers
  │                              └── loop back to [B]
  └─ complete → [G] Outputs
```
The orchestrator is a **deterministic state machine** (plain Python), not an LLM. It owns the loop, the budgets, and termination. LLM agents are called as typed functions.

States: `INGESTED → SELECTED → EXTRACTED → CHECKED → (QUESTIONING ⇄ ANSWERED)* → COMPLETE → RENDERED`.

## 3. Components

### [A] Ingestion
Inputs:
1. ChatGPT data export (zip containing `conversations.json`; messages form a tree under `mapping`, each with `create_time`). Keep only the active branch: walk from `current_node` up through `parent` to the root. Edited and regenerated branches are dropped.
2. Claude data export (`conversations.json`; `chat_messages` with `created_at`).
3. Pasted text (no timestamps; the user can optionally give a date).
4. Native Uptake portal chat.

> Export formats change. Verify against a freshly generated real export from your own account (not health-related), and write the parser defensively with schema-version detection.

Output: a list of `SourceMessage {id, source, chat_id, chat_title, role: user|assistant, timestamp|null, text}`.

Pre-filter (health relevance):
- Binary classification per conversation: health-relevant or not. Non-health chats (recipes, code) are excluded from extraction.
- Implemented behind a `RelevanceClassifier` interface (`backend/app/classifiers/relevance.py`). Not an agent; implementations are swappable.
- Default implementation: one LLM call. Model from config; prompt in `prompts/relevance_classifier.md`.
- The patient reviews the result and deselects conversations before processing.

### [B] Red-flag safety screen

> **Removed 2026-12-05 (user decision): there is no red-flag screening or escalation. See DECISIONS.md.** The text below is kept as history.

Order and scope:
- Runs after the health-relevance pre-filter and the patient's conversation selection, and before every agent.
- Screens every message in the selected conversations at ingestion, and every new patient message.
- Deselected conversations are not screened.

Triggers if either check hits (OR):
1. A deterministic keyword/rule list (chest pain with exertion, stroke signs, suicidal ideation, severe allergic reaction, etc.), kept in `schemas/red_flags.yaml`.
2. An LLM classifier with high recall.

On a hit: show a fixed, pre-written escalation message (call 911 / 988 / go to the ER, as appropriate), flag the session for the provider, and end the intake (state `ESCALATED`; no further questions). Historical mentions in old transcripts ("I had chest pain in March") get flagged for the provider, not escalated as an emergency, and the intake continues. Use the timestamp plus present-tense detection to tell them apart.

### [C] Extraction agent
Input: health-relevant `SourceMessage`s. Output: `ClinicalFact[]`:
```
ClinicalFact {
  id, category: symptom | condition | medication | supplement | allergy | procedure |
                family_history | social_history | self_reported_measurement |
                patient_question | provider_preference | goal | exposure | reported_result,
  name, normalized_code?: {system: SNOMED|ICD10CM|RxNorm, code, display},
  attributes: { onset, location, duration, character, aggravating, relieving,
                timing, severity_0_10, ... }   # OLDCARTS for symptoms
  negated: bool,                      # "no fever"
  subject: self | family:<relation> | other | hypothetical,
  asserted_by: patient | ai_suggestion | clinician_reported,   # "my doctor said…"
  certainty: confirmed | suspected | unsure,
  observed_at?, reported_at,          # when it happened vs. when they said it
  evidence: [{chat_id, message_id, quote}]
}
```
Process the transcripts chronologically, conversation by conversation, then run a **reconciliation pass** that merges duplicates, tracks how a symptom changes over time (e.g. severity 4 in Jan → 7 in Mar), and keeps contradictions instead of silently overwriting them (surface them as questions).

### [D] Completeness checker
Reads `schemas/intake_form.yaml`.

**Intake form format**
- One root key per form. The current form is `dermatology_soap_note`, a demo form.
- Under the root: a nested tree of sections. Each leaf is a field, and its value says how the patient answers it:
  - `str`: a narrative. A question may use free text, a date, or a 0–10 scale, whichever fits it.
  - `text`: one free-text answer. `date`: one date.
  - A list of options: a checklist. The patient ticks any that apply; code adds "None of these" and the opt-outs.
- A form-filling question takes its input from the fields it targets. Checklist questions get the form's options; a question whose answer type a target field does not allow is discarded.
- Field id = dotted path from the root, e.g. `subjective.presenting_concern.rash_history`.
- Top-level `clinician_only`: list of dotted paths (whole sections or single fields). These are filled by the provider or scribe, are excluded from completeness checks, and render blank in outputs.
- Target fields: every leaf not covered by `clinician_only`.
- Forms are swappable data. Provider-uploaded forms are out of scope for v1.

**Checks**
- **Layer 1 (deterministic):** is there any fact or answer mapped to the target field?
- **Layer 2 (LLM):** is what we have specific enough? ("a while ago" is not an acceptable onset.)
- Output: `Gap[] {field_id, reason: missing|vague|contradictory, current_evidence}`.
- "Prefer not to say", "don't know", and "not applicable" are valid terminal answers. Don't re-ask.

### [E] Research + question generator agent
Input: gaps, facts so far, chief complaint. Tools (wrap each as a typed tool). Search queries hold clinical terms only: the wrapper rejects any query containing a `patient_details` value (name, dob, etc.).
- **Web search restricted to an allowlist** (nih.gov, cdc.gov, nhs.uk, mayoclinic.org, clevelandclinic.org, jamanetwork.com, specialty society sites)
- **NLM Clinical Table Search Service:** conditions, ICD-10-CM, RxTerms autocomplete (also used for normalization in [C]).

Output: `FollowUpQuestion[]`:
```
FollowUpQuestion {
  id, kind: form_filling | context_enriching,
  text, answer_type: scale|yes_no|choice|date|free_text, choices?,
  target_field_ids, clinical_rationale (provider-only reasoning),
  evidence_snippets: list[tuple[PatientTranscriptSnippet, ExternalSourceSnippet]],
  sources[], priority 1-5
}

PatientTranscriptSnippet {quote: str, message_id: str}
ExternalSourceSnippet {quote: str, source_url: str}
```

Two kinds of questions:
1. **`form_filling`:** closes gaps from [D].
2. **`context_enriching`:** what a good clinician would ask given the complaint (e.g. for recurring headaches: visual aura? worse in the morning? new medication started around onset?). Grounded in tool results and cited.

#### Grounding rules
- Tuple order in `evidence_snippets` is (patient transcript, external source). Both snippets and their references are non-null.
- `context_enriching`: `evidence_snippets` has ≥ 1 tuple.
- `form_filling`: `target_field_ids` is non-empty, and every id is an open `Gap.field_id` from the current [D] output. `evidence_snippets` may be empty; the gap's `current_evidence` carries any patient quotes.
- Both kinds: `clinical_rationale` is required.
- A gap id is targeted by at most one question per round.

#### Grounding validator
Deterministic code, not an LLM. A question that fails any check is dropped and logged.
- Every `PatientTranscriptSnippet.quote` appears verbatim in the message `message_id`.
- Every `ExternalSourceSnippet.quote` appears verbatim in a page fetched by a tool wrapper during this run.
- Every `source_url` is on the allowlist.
- `kind`, `target_field_ids`, and `evidence_snippets` satisfy the grounding rules above.

#### Principles for a good question
| Principle | Good | Avoid |
|---|---|---|
| Targets a real gap or useful context | "About how many flare-ups have you had in the last 3 months?" | Asking something already answered in the transcript |
| One idea per question | "Have you had a fever?" | "Do you have fever, chills, or night sweats and when did they start?" |
| Plain language (~6th–8th grade); use the patient's own words when possible | "Do you wake up at night short of breath?" | "Any paroxysmal nocturnal dyspnea?" |
| Neutral, not leading | "How has the pain changed since it started?" | "That pain is probably getting worse, right?" |
| Never names a diagnosis or implies something serious | "Have you noticed any weight change?" | "Have you considered this might be a tumor?" |
| Answerable by a patient | "Has a doctor ever told you your kidney numbers were off?" | "What was your eGFR?" (unless they've mentioned labs) |
| Anchored in time, not vague | "In the past month…" / "Since it started…" | "Do you get these often?" |
| Non-judgmental, especially for sensitive topics | "Do you smoke or vape?" | "Do you still smoke?" |
| Always lets the patient opt out | Include "Not sure" and "Prefer not to say" | Forcing an answer on sensitive topics |
| Grounded (see grounding rules) | Form-filling: targets an open gap. Context-enriching: cites ≥ 1 (patient quote, external source) pair. Both: has a `clinical_rationale` | No open gap and no citation pair; no rationale |

#### Ordering within a batch
Easy, factual questions first; sensitive ones (sexual health, substances, mood) later, with a one-line note that skipping is fine.

### [F] Question delivery
- Prepare batches of up to **3 questions** and show them one at a time in chat. Use structured inputs and offer the same opt-outs on every question.
- Ask about open SOAP gaps first. An intake can ask up to **20 form-filling questions** and **6 extra questions**. A field already targeted by a delivered question stays out of later batches. Any remaining gaps appear in the provider summary.
- Save each answer immediately and extract its facts in the background. While a batch is open, a background job prepares the next one from the latest facts, answers, and gaps available to it.
- At the end of a batch, check the prepared questions against newly committed facts and answers, previously targeted fields, and duplicate wording. Serve the surviving questions immediately. If they all became stale, prepare another batch from fresh state. The chat polls while it waits.
- When the budgets are spent or the generator supplies no more eligible questions, tell the patient the intake is done. Finish extraction and render the summary in the background.

### [G] Outputs
1. **Pre-visit summary (provider view)**, rendered in the order of the intake form:
   - **S:** target fields of `chief_complaint`, `subjective`, and `review_of_systems`. Chief complaint in the patient's words. HPI narrative generated *only* from facts with citations (each sentence links to fact ids → source quotes). ROS lists positives and pertinent negatives.
   - **O, A, P:** blank, for the clinician.
   - All `clinician_only` fields render blank.
   - **Patient notes** (separate section, outside SOAP), from `patient_notes`:
     - Patient's questions and goals for this visit.
     - Conditions the patient has researched or been told about by an AI, labeled as such.
     - Patient-reported measurements and results (home BP, weight, glucose, wearable data, lab results mentioned), labeled "patient-reported".
   - Plus: open gaps, contradictions, red flags, and data provenance (which chats, date range).
2. **Symptom timeline:** a table and chart. Rows: `date | symptom | attribute | value | severity | source (msg link)`. It gives a longitudinal view of how each symptom changed.
3. **Patient view:** plain-language version of the summary.
4. **Exports:** PDF; JSON; optionally a FHIR R4 `Bundle` (QuestionnaireResponse + Condition/Observation/MedicationStatement resources) for future EHR integration.

## 4. Data & storage
Hosted Supabase is the only database. Tables: `patients, sessions, source_messages, facts, fact_evidence, gaps, questions, answers, outputs, agent_runs`. Facts are append-only with `superseded_by` to preserve history.

## 5. Evaluation (build early, run often)
- **Fixtures:** 10 synthetic patient histories with dermatological issues; one has symptoms of hidradenitis suppurativa (not diagnosed). Generate realistic patients with **Synthea**, then have an LLM write realistic ChatGPT and Claude conversation exports *from* each record over ≥ 3 simulated months. Tricky cases spread across the set: AI-suggested diagnosis, a parent's symptoms, a negation, a contradiction, a non-health conversation, a prompt-injection string. The Synthea record is the hidden ground truth.
- **Simulated patient:** an LLM role-playing the patient with access to the hidden record answers the follow-up questions. That lets you run the whole loop end to end automatically.
- **Metrics:**
  - Extraction precision/recall vs. ground truth; **hallucinated-fact rate** (facts without valid evidence spans, which must be 0); attribution errors (`subject`, `asserted_by`).
  - Intake completeness at end of loop; questions asked to reach it (efficiency).
  - Red-flag scores on the adversarial set in `evals/red_flags/` (emergency, historical, near-miss cases). Target: 100% recall on emergency cases.
- `make eval` prints a scorecard and writes it to `evals/results/<timestamp>.json`, so prompt changes can be compared.

## 6. Suggested repo layout
```
uptake/
  CLAUDE.md
  docs/
    SPEC.md
    PLAN.md
    DECISIONS.md
  schemas/
    intake_form.yaml
    red_flags.yaml
  prompts/
    relevance_classifier.md
    safety.md
    extractor.md
    reconciler.md
    completeness.md
    question_gen.md
    summarizer.md
    simulated_patient.md
  backend/app/
    ingest/
      chatgpt.py
      claude.py
      paste.py
      portal.py
    classifiers/
      relevance.py
    agents/
      safety.py
      extractor.py
      reconciler.py
      completeness.py
      question_gen.py
      summarizer.py
    tools/
      clinical_tables.py
      web_search.py
    orchestrator.py
    models.py
    config.py
    db.py
    api.py
  frontend/
    (Next.js: upload, chat, review,
     provider view, timeline)
  fixtures/
  evals/
    simulated_patient.py
    red_flags/
    results/
  runs/
  .env.example
  docker-compose.yml
  Makefile
```

