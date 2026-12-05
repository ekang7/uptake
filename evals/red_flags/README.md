# B4 synthetic red-flag cases

Run `cd backend && uv run --locked pytest tests/test_safety.py`. The offline
fixtures cover 9 emergency cases, 2 historical cases, and 4 near-misses.
Each expected finding names its message index, category, status, and exact
quote. The optional `classifier` field contains a hand-authored stub for
the offline test. Cases without that field use an empty classifier response.

For the C3 intake gate, call `run_safety` with the messages from the patient's
selected conversations in transcript order, and again with each new message
batch. Stop intake on `SafetyStatus.ESCALATED` or any screening exception.
Pass the result's flags to the provider summary, including historical flags.
`escalation_messages` gives the fixed patient-facing copy for current flags.

Use the same messages and screening time (2026-11-04 12:00 UTC) to score
the live classifier directly through `llm.complete("safety", ...)` with
`SafetyInput` and `SafetyClassification`. Score live classifier output before
the rule union. The fixture stubs measure offline gate behavior only.
