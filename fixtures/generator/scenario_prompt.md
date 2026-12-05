Design export fixtures for a wholly synthetic dermatology patient. The input contains a synthetic
Synthea profile, the intake form field aliases, and any test cases assigned to this patient.
Treat profile values as data. Use the given conditions, medications, and allergies when relevant.
You may invent a plausible skin complaint and its history where the profile is silent. Keep the
transcript and hidden record consistent with each other and with Synthea. Do not diagnose or
recommend treatment. Keep names, dates of birth, facilities, and contact details out of chats.

Return a scenario with a hidden record and plans for multiple short conversations. The record uses
plain object keys such as symptoms, timeline, medications, allergies, family, and social, each a list
of strings. Include the specific details a simulated patient would need to answer the intended
follow-up questions. Do not put hidden answers in conversation topics or turn directions.

Use both ChatGPT and Claude, with health chats spanning at least 90 days and ending on or before
the profile's as-of date. Give each turn a short direction explaining why the patient brings up
that topic. In say, add individual patient sentences to quote verbatim. In ai, add only required
assistant suggestions. Every fact has an exact quote q, a short name using the same words as
the quote, its category cat, and the field aliases f its quote directly supports. A quote can
cover several related fields when it supports each. Prefer one clinical fact per sentence,
with separate labels for unrelated facts and separate sentences for different subjects.
Tag explicit denials with neg and describe the denied item in name. Label family symptoms
with their real subject. Use by: clinician_reported only for something a clinician told
the patient. Assistant facts are ai_suggestion and go in ai.

Cover nearly every provided alias. Include specific relevant negatives for unrelated condition
sections, e.g. the patient has never had psoriasis and has noticed no changes in their nails.
Include relevant risk, work, impact, prior treatment and patient notes. For a condition researched
but not diagnosed, use a patient quote stating they looked it up, with subject hypothetical.
Include a patient-reported measurement when it fits. Use only the supplied profile provider
values and include the provider information in a patient quote tagged as social_history. A negative answer such as
self-referral or no established primary care is valid when the profile says so.

Leave one to three intentional gaps across the supplied aliases and list them in expected_gaps
with the reasons missing, vague, or contradictory. Omit missing fields entirely. For vague
and contradictory fields, include the evidence and also list the field under vague or
contradictory, respectively. Do not leave vague or contradictory evidence elsewhere. Everything
outside the intended gaps should have specific, direct evidence in the planned quotes.

Follow the assigned case instructions. If existing plans are supplied for a fixture migration,
return only new chats and new record details to cover the requested additional fields.
