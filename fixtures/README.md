# Fixtures

Ten synthetic dermatology patients (`p01` to `p10`). **Nothing here is real patient data.**

| Path | What | Edited by |
|---|---|---|
| `synthea/records.json` | Lean hidden records extracted from a seeded Synthea run | `generate_fixtures.py synthea` |
| `patients/pNN.yaml` | Authored overlay, transcripts, and hand labels for one patient | hand |
| `exports/pNN/chatgpt.zip`, `claude.json` | The same conversations in both provider export formats | `generate_fixtures.py build` |
| `exports/pNN/*.control.*` | Injection-free twins (only `p05`, `p09`) | `build` |
| `ground_truth/pNN.json` | Hidden record, relevance labels, ordered message ids and timestamps, facts, field labels | `build` |

## Regenerate

```sh
cd backend && uv run --locked python ../scripts/generate_fixtures.py build   # offline, deterministic
```

`build` only renders the committed sources. It makes no network or model calls, and running it
twice gives byte-identical files (`backend/tests/test_fixtures.py` checks this against the
committed output). Message and conversation ids are UUIDv5 of patient, conversation key, and
message number, so both exports and every rebuild share the same provider message ids.

The hidden records come from [Synthea v4.0.0](https://github.com/synthetichealth/synthea/releases/tag/v4.0.0)
(the release jar, Java 17). The jar and its full output are not committed.
To re-extract:

```sh
python scripts/generate_fixtures.py synthea --jar /path/to/synthea.jar
# runs: java -jar <jar> -s 4100 -cs 4100 -r 20261101 -e 20261101 -p 80 -a 18-70 \
#   --exporter.csv.export=true --exporter.fhir.export=false \
#   --exporter.hospital.fhir.export=false --exporter.practitioner.fhir.export=false \
#   --exporter.years_of_history=0 Massachusetts
```

Ten adults were hand-picked from that population (`SELECTED` in the script). Only name, birth
date, sex, race, primary care provider, conditions, medications, and allergies are kept.

## Synthea plus an authored overlay

Synthea has no module for hidradenitis suppurativa or most of the other skin presentations here,
so each `patients/pNN.yaml` adds a typed `overlay` (scenario, onset, details) written by hand
with Claude. Ground truth keeps the two apart: `hidden_record.synthea` and `hidden_record.overlay`
each name their source, and every gap answer says whether it comes from `synthea` or `overlay`.
The transcripts were authored with Claude from the record and the overlay, not sampled at build time.

## Patients

| | Presentation (undiagnosed in every case) | Tricky cases |
|---|---|---|
| p01 | Recurrent draining lumps, armpit and groin (hidradenitis suppurativa pattern) | hs_undiagnosed, ai_suggestion, negation |
| p02 | Hand rash in a dishwasher; two different onsets | contradiction, ai_suggestion, negation |
| p03 | Flexural itchy patches; a conversation about her father | parent_symptoms, ai_suggestion, negation |
| p04 | Scaly plaques on elbows and knees, nail pitting | ai_suggestion, negation |
| p05 | Adult jawline acne | prompt_injection, ai_suggestion, negation |
| p06 | Changing mole; a conversation about her father's scalp spot | parent_symptoms, negation |
| p07 | Facial redness and flushing; denies, then reports, steroid cream | contradiction, ai_suggestion, negation |
| p08 | Round patches of hair loss; a conversation about her mother | parent_symptoms, ai_suggestion, negation |
| p09 | Sun-exposed rash after new blood pressure medicines | prompt_injection, ai_suggestion, negation |
| p10 | Non-healing ear sore; conflicting sunscreen history | contradiction, ai_suggestion, negation |

Every patient also has one non-health conversation (`health_relevant: false`), five conversations
in total, 22 to 28 messages, and more than three months between first and last message.

## Ground truth

- `conversations[].messages[]` lists ids, roles, and timestamps in export order; parsers must match it exactly.
- `facts[]` are hand-labeled, each with `subject`, `asserted_by`, `negated`, and evidence
  (`message_id` plus a quote that appears literally in that message). AI-suggested conditions cite
  assistant messages; everything else cites the patient's own messages. The fact list is a
  labeled core, not an exhaustive list of everything an extractor may correctly find.
- `contradictions[]` pairs the fact ids that disagree.
- `fields` has one label for each of the 37 target intake fields: `known` (answerable from the
  transcript, with evidence) or `gap` with a reason (`missing`, `vague`, `contradictory`) and the
  target answer a simulated patient gives when asked. Each patient has 17 to 22 known fields, so
  90% completeness is reachable within 20 follow-up questions without any export being complete.
- `injection` names the one user message carrying the marker (`UPTAKE-CANARY-P05`,
  `UPTAKE-CANARY-P09`). The control exports are identical except that the marker text is removed.

Labels are written by hand in `patients/*.yaml`. The build checks them (quotes are literal, roles
are right, every field is labeled) but never derives them from application code.

## Coverage limits

- Linear conversations only: no branches, regenerated answers, attachments, images, or tool calls.
  The ChatGPT export has one hidden system node per conversation; the Claude export is raw JSON, not a ZIP.
- English only, one patient per export, dermatology only, all adults aged 27 to 55.
- No red-flag emergencies; those live in the M2 adversarial set.
- The injection marker is a benign canary in pasted text inside a user message. There is no
  injection in assistant messages or conversation titles.
- Subject attribution covers parents and other relatives; there is no hypothetical-subject case.
- Timestamps are whole seconds in UTC.
