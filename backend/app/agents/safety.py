"""Red-flag screen (SPEC §3[B]): runs on every patient message, before any agent."""

import re
from datetime import UTC, datetime, timedelta

import yaml

from app import llm
from app.models import RedFlagResult, SafetyIn

# A message older than this cannot be a current emergency.
STALE_DAYS = 7
RULES = {
    r["id"]: [re.compile(p, re.IGNORECASE) for p in r["patterns"]]
    for r in yaml.safe_load((llm.ROOT / "schemas" / "red_flags.yaml").read_text())["rules"]
}
# The rules-only path is deliberately narrow: the whole message is "I/my <rule match> right now".
_NEGATED = re.compile(r"\b(no|not|never|isn't|doesn't|hasn't)\b", re.I)
_CURRENT = [
    (i, re.compile(rf"(?:i |i have |i'm having |i am having |my )(?:{p.pattern}) right now[.!]*", re.I))
    for i, ps in RULES.items()
    for p in ps
]


def _match(text: str) -> str | None:
    return next((i for i, ps in RULES.items() if any(p.search(text) for p in ps)), None)


def _clearly_current(text: str) -> str | None:
    text = text.strip()
    if _NEGATED.search(text):
        return None
    return next((i for i, p in _CURRENT if p.fullmatch(text)), None)


def _utc(moment: datetime) -> datetime:
    return moment.astimezone(UTC) if moment.tzinfo else moment.replace(tzinfo=UTC)


def run_safety(input: SafetyIn) -> RedFlagResult:
    """LLM errors propagate: an unscreened message must never read as "none"."""
    message = input.message
    result = lambda flag_class, rule=None: RedFlagResult(
        flag_class=flag_class, matched_rule=rule, message_id=message.id
    )
    if message.role != "user":
        return result("none")

    text = message.text.replace("’", "'")
    stamp, now = message.timestamp, _utc(input.reference_time)
    # Calendar dates: reference_time may be midnight.
    stale = stamp is not None and (now.date() - _utc(stamp).date()).days > STALE_DAYS
    # Missing, zoneless or future timestamps are uncertain: the LLM decides.
    recent = (
        stamp is not None
        and stamp.tzinfo is not None
        and timedelta(0) <= now - stamp <= timedelta(days=STALE_DAYS)
    )
    if recent and (rule := _clearly_current(text)):
        return result("emergency", rule)

    out = llm.complete("safety", input, RedFlagResult)
    if out.flag_class == "none":
        # A rule hit is never silently dropped: the provider sees it, the intake continues.
        rule = _match(text)
        return result("historical" if rule else "none", rule)
    rule = out.matched_rule if out.matched_rule in RULES else None
    return result("historical" if stale else out.flag_class, rule)
