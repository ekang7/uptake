"""Red-flag screen (SPEC §3[B]): runs on every patient message, before any agent."""

import re

import yaml

from app import llm
from app.models import RedFlagResult, SafetyIn

# A message older than this cannot be a current emergency.
STALE_DAYS = 7
RULES = {
    r["id"]: [re.compile(p, re.IGNORECASE) for p in r["patterns"]]
    for r in yaml.safe_load((llm.ROOT / "schemas" / "red_flags.yaml").read_text())["rules"]
}
# The rules-only path is deliberately narrow: a plain first-person sentence saying "right now".
_FIRST_PERSON = re.compile(r"(i |i'm |i am |i've |my (chest|face|throat|tongue|lips?|skin) )", re.I)
_DOUBT = re.compile(
    r"\?|\b(no|not|never|if|when|had|was|were|would|could|ago|like|used to|don't|isn't|haven't)\b", re.I
)


def _match(text: str) -> str | None:
    return next((i for i, ps in RULES.items() if any(p.search(text) for p in ps)), None)


def _clearly_current(text: str) -> str | None:
    for sentence in re.split(r"(?<=[.!?])\s+|\n", text):
        sentence = sentence.strip()
        if (
            _FIRST_PERSON.match(sentence)
            and "right now" in sentence.lower()
            and not _DOUBT.search(sentence)
            and (rule := _match(sentence))
        ):
            return rule
    return None


def run_safety(input: SafetyIn) -> RedFlagResult:
    """LLM errors propagate: an unscreened message must never read as "none"."""
    message = input.message
    result = lambda flag_class, rule=None: RedFlagResult(
        flag_class=flag_class, matched_rule=rule, message_id=message.id
    )
    if message.role != "user":
        return result("none")

    text = message.text.replace("’", "'")
    # Calendar dates: reference_time may be midnight, or differ in timezone awareness.
    stale = (
        message.timestamp is not None
        and (input.reference_time.date() - message.timestamp.date()).days > STALE_DAYS
    )
    if message.timestamp is not None and not stale and (rule := _clearly_current(text)):
        return result("emergency", rule)

    out = llm.complete("safety", input, RedFlagResult)
    if out.flag_class == "none":
        return result("none")
    rule = _match(text) or (out.matched_rule if out.matched_rule in RULES else None)
    return result("historical" if stale else out.flag_class, rule)
