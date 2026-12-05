"""Masks patient identifiers (name, date of birth, email, phone) in what is written to runs/."""

import json
import re

MASK = "[REDACTED]"
_EMAIL = r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"
_PHONE = r"(?<![\w.])(?:\+?1[ .-]?)?(?:\(\d{3}\)|\d{3})[ .-]?\d{3}[ .-]?\d{4}(?!\w)"
_SYNTHEA_NAME = r"\b[A-Z][^\W\d_A-Z]+(?:['-][^\W\d_]+)*\d{2,}\b"
# shortcut: a name or birth date is only recognised after one of these cues (or as a Synthea name);
# pass the patient's details in once something in the app holds them.
_NAME = r"(?i:\bmy name is|\bpatient name\s*:|\bname\s*:)\s*([A-Z][\w'-]+(?: [A-Z][\w'-]+){0,3})"
_DOB = (
    r"(?i:\bdob|\bdate of birth|\bborn(?: on)?|\bbirthday(?: is)?)\s*(?:is\b|:)?\s*"
    r"(\d{4}-\d\d-\d\d|\d{1,2}/\d{1,2}/\d{2,4}|(?:\d{1,2} )?[A-Z][a-z]+\.? (?:\d{1,2},? )?\d{4})"
)


def _demographics(node):
    """Yields (key, value) for demographics.name and .dob, also in a record embedded as a string."""
    if isinstance(node, str) and node.lstrip().startswith("{"):
        try:
            node = json.loads(node)
        except ValueError:
            return
    if isinstance(node, dict):
        person = node.get("demographics")
        if isinstance(person, dict):
            yield from ((k, str(person[k])) for k in ("name", "dob") if person.get(k))
        node = list(node.values())
    if isinstance(node, list):
        for child in node:
            yield from _demographics(child)


def redact(value, context: str = ""):
    """A copy of the JSON-like `value` with identifiers masked. An identifier introduced by a cue
    or in a demographics record in `value` or `context` (the agent's input) is masked everywhere
    in `value`."""
    seen = f"{value} {context}"
    known = set(re.findall(_DOB, seen))
    names = re.findall(_NAME, seen)
    for key, found in (*_demographics(context), *_demographics(value)):
        if key == "name":
            names.append(found)
        else:
            known.add(found)
    for name in names:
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
