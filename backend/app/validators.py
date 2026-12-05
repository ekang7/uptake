"""Deterministic grounding checks (SPEC §3[C], §3[E]). Each returns error strings; [] means pass."""
import re
from urllib.parse import urlsplit

from app.models import (
    ALLOWLIST,
    ClinicalFact,
    FetchedPage,
    FollowUpQuestion,
    SourceMessage,
    quote_in,
)

# shortcut: hand-picked term lists, not a classifier; paraphrased diagnoses slip through. Upgrade to an LLM check.
DIAGNOSIS = re.compile(
    r"\b(acne|rosacea|eczema|dermatitis|psoriasis|hidradenitis|melanoma|carcinoma|cancer|tumou?r|lupus|diabetes|lymphoma|shingles|cellulitis)"
)
SENSITIVE = re.compile(r"\b(sex|sexual|smok|vap|tobacco|alcohol|drug|substance|mood|depress|anxi|suicid|self-harm)")
NOT_SURE, PREFER_NOT = "Not sure", "Prefer not to say"


def check_fact(fact: ClinicalFact, messages_by_id: dict[str, SourceMessage]) -> list[str]:
    errors = []
    for ev in fact.evidence:
        msg = messages_by_id.get(ev.message_id)
        if msg is None:
            errors.append(f"{fact.id}: message {ev.message_id!r} not found")
        elif msg.chat_id != ev.chat_id:
            errors.append(f"{fact.id}: message {ev.message_id!r} is not in chat {ev.chat_id!r}")
        elif not quote_in(msg.text, ev.quote):
            errors.append(f"{fact.id}: quote not in message {ev.message_id!r}")
    return errors


def _allowed(url: str) -> bool:
    host = urlsplit(url).hostname or ""
    return any(host == d or host.endswith("." + d) for d in ALLOWLIST)


def check_question(
    q: FollowUpQuestion,
    open_gap_ids: set[str],
    messages_by_id: dict[str, SourceMessage],
    fetched_pages: list[FetchedPage],
) -> list[str]:
    errors = []

    def err(msg: str) -> None:
        errors.append(f"{q.id}: {msg}")

    if q.kind == "form_filling":
        if not q.target_field_ids:
            err("form_filling needs target_field_ids")
        for field in q.target_field_ids:
            if field not in open_gap_ids:
                err(f"target {field!r} is not an open gap")
    elif not q.evidence_snippets:
        err("context_enriching needs at least one evidence pair")
    if not q.clinical_rationale.strip():
        err("clinical_rationale is empty")
    for transcript, external in q.evidence_snippets:
        msg = messages_by_id.get(transcript.message_id)
        if msg is None or not quote_in(msg.text, transcript.quote):
            err(f"patient quote not in message {transcript.message_id!r}")
        if not _allowed(external.source_url):
            err(f"{external.source_url} is not on the allowlist")
        page = next((p for p in fetched_pages if p.url == external.source_url), None)
        if page is None or not quote_in(page.text, external.quote):
            err(f"external quote not in fetched page {external.source_url}")
    if q.answer_type == "choice" and not {NOT_SURE, PREFER_NOT} <= set(q.choices or []):
        err(f"choice question needs {NOT_SURE!r} and {PREFER_NOT!r}")
    if DIAGNOSIS.search(" ".join([q.text, *(q.choices or [])]).lower()):
        err("names a diagnosis")
    return errors


def order_batch(questions: list[FollowUpQuestion]) -> list[FollowUpQuestion]:
    """Easy questions first, by priority; sensitive topics last."""
    return sorted(questions, key=lambda q: (bool(SENSITIVE.search(q.text.lower())), q.priority))
