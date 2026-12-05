"""Extraction agent (SPEC §3[C]): messages -> ClinicalFacts with verbatim evidence."""

import hashlib
import logging
import re
from datetime import UTC, datetime

from app import llm
from app.intake_form import is_target
from app.models import ClinicalFact, ExtractorIn, ExtractorOut, NormalizedCode, SourceMessage
from app.tools import clinical_tables
from app.validators import check_fact

log = logging.getLogger(__name__)
AI_FIELD = "patient_notes.conditions_researched_or_ai_suggested"


def stems(text: str) -> set[str]:
    """Crude word stems ("itching" ~ "itchy") for asking whether two strings name the same thing."""
    return {w[:4] for w in re.findall(r"[a-z]{3,}", text.casefold())} - {"and", "the", "for", "with", "due", "from"}


def _conversations(messages: list[SourceMessage]) -> list[list[SourceMessage]]:
    """One list per chat, oldest chat first, undated chats last; dated turns oldest first."""
    chats: dict[str, list[SourceMessage]] = {}
    for m in messages:
        chats.setdefault(m.chat_id, []).append(m)
    latest = datetime.max.replace(tzinfo=UTC)
    for chat in chats.values():
        # A chat with any undated turn (a paste) keeps its input order.
        if all(m.timestamp for m in chat):
            chat.sort(key=lambda m: m.timestamp)
    return sorted(chats.values(), key=lambda c: min((m.timestamp for m in c if m.timestamp), default=latest))


def _code(name: str) -> NormalizedCode | None:
    """ICD-10-CM code on an exact name match only: a near match could assert a diagnosis nobody stated."""
    # The conditions and rxterms tables return no codes, so medications stay uncoded.
    try:
        hits = clinical_tables.search("icd10cm", name)
    except Exception as e:  # a lookup outage must not lose the fact
        log.warning("code lookup failed: %s", type(e).__name__)
        return None
    wanted = {name.casefold(), f"{name.casefold()}, unspecified"}
    return next(
        (NormalizedCode(system="ICD10CM", code=c, display=d) for c, d in hits if c and d.casefold() in wanted),
        None,
    )


def _finish(fact: ClinicalFact, messages: dict[str, SourceMessage]) -> ClinicalFact:
    """Set in code everything the model must not decide. `fact` has passed check_fact."""
    cited = [messages[e.message_id] for e in fact.evidence]
    update = {
        "reported_at": max((m.timestamp for m in cited if m.timestamp), default=None),
        "superseded_by": None,
        "field_ids": [f for f in fact.field_ids if is_target(f)],
    }
    # If the assistant is cited at all, the patient's own quotes must name the thing, else it is the AI's.
    own = " ".join(e.quote for e in fact.evidence if messages[e.message_id].role == "user")
    if any(m.role == "assistant" for m in cited) and not (own and stems(fact.name) <= stems(own)):
        update["asserted_by"] = "ai_suggestion"
    if update.get("asserted_by", fact.asserted_by) == "ai_suggestion":
        update["field_ids"] = [AI_FIELD]
    fact = fact.model_copy(update=update)
    # A content hash, so reruns and cassette replays give the same ids.
    body = fact.model_dump_json(exclude={"id", "normalized_code"})
    code = _code(fact.name) if fact.category == "condition" else None
    return fact.model_copy(update={"id": "f-" + hashlib.sha256(body.encode()).hexdigest()[:16], "normalized_code": code})


def run_extractor(input: ExtractorIn) -> ExtractorOut:
    """Returns only the facts found in `input.messages`; existing facts are context."""
    found: dict[str, ClinicalFact] = {}
    for chat in _conversations(input.messages):
        messages = {m.id: m for m in chat}
        out = llm.complete("extractor", ExtractorIn(messages=chat, existing_facts=input.existing_facts), ExtractorOut)
        for fact in out.facts:
            errors = check_fact(fact, messages)
            if errors:
                # A count only: the errors echo model-supplied ids, and quotes and names are health data.
                log.warning("dropped a fact that failed evidence checks (%d errors)", len(errors))
                continue
            fact = _finish(fact, messages)
            if not fact.field_ids:
                log.warning("dropped an unmapped fact: no target field id")
                continue
            found[fact.id] = fact
    return ExtractorOut(facts=list(found.values()))
