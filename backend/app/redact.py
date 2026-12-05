"""Masks patient identifiers (name, date of birth, email, phone) in what is written to runs/."""

import re

MASK = "[REDACTED]"
_EMAIL = r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"
_PHONE = r"(?<![\w.])(?:\+?1[ .-]?)?(?:\(\d{3}\)|\d{3})[ .-]?\d{3}[ .-]\d{4}(?!\w)"
_SYNTHEA_NAME = r"\b[A-Z][^\W\d_A-Z]+(?:['-][^\W\d_]+)*\d{2,}\b"
# shortcut: a name or birth date is only recognised after one of these cues (or as a Synthea name);
# pass the patient's details in once something in the app holds them.
_NAME = r"(?i:\bmy name is|\bpatient name\s*:|\bname\s*:)\s*([A-Z][\w'-]+(?: [A-Z][\w'-]+){0,3})"
_DOB = (
    r"(?i:\bdob|\bdate of birth|\bborn(?: on)?|\bbirthday(?: is)?)"
    r"""[\s:"'\\]*(?:is\b)?[\s:"'\\]*"""  # includes the escaped quotes of JSON inside JSON
    r"(\d{4}-\d\d-\d\d|\d{1,2}/\d{1,2}/\d{2,4}|(?:\d{1,2} )?[A-Z][a-z]+\.? (?:\d{1,2},? )?\d{4})"
)


def redact(value, context: str = ""):
    """A copy of the JSON-like `value` with identifiers masked. An identifier introduced by a cue
    anywhere in `value` or `context` (the agent's input) is masked everywhere in `value`."""
    seen = f"{value} {context}"
    known = set(re.findall(_DOB, seen))
    for name in re.findall(_NAME, seen):
        known |= {name, *(part for part in name.split() if len(part) > 2)}
    # Longest first, so a full name is masked before its parts.
    literals = [rf"(?<!\w){re.escape(k)}(?!\w)" for k in sorted(known, key=len, reverse=True)]
    pattern = re.compile("|".join([*literals, _EMAIL, _PHONE, _SYNTHEA_NAME]))

    def walk(v):
        if isinstance(v, str):
            return pattern.sub(MASK, v)
        if isinstance(v, dict):
            return {k: walk(x) for k, x in v.items()}
        if isinstance(v, list):
            return [walk(x) for x in v]
        return v

    return walk(value)
