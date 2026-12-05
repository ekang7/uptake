"""Deterministic grounding checks (SPEC §3[C], §3[E]). Each returns error strings; [] means pass."""
import re
from urllib.parse import urlsplit

from app.models import (
    ALLOWLIST,
    NONE_OF_THESE,
    ClinicalFact,
    FetchedPage,
    FieldInput,
    FollowUpQuestion,
    SourceMessage,
    quote_in,
)

# shortcut: hand-picked term lists, not a classifier; paraphrased diagnoses slip through. Upgrade to an LLM check.
DIAGNOSIS = re.compile(
    r"\b(acne|rosacea|eczema|dermatitis|psoriasis|hidradenitis|melanoma|carcinoma|cancer|tumou?r|lupus|"
    r"diabetes|lymphoma|shingles|cellulitis|ringworm|urticaria)"
)
SENSITIVE = re.compile(r"\b(sex|sexual|smok|vap|tobacco|alcohol|drug|substance|mood|depress|anxi|suicid|self-harm|genit)")
GENITAL_FIELD = "mucosal_genital_skin_symptoms"  # intake form field (SPEC §3[D])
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
    try:
        parts = urlsplit(url)
    except ValueError:  # malformed, e.g. an unclosed IPv6 bracket
        return False
    host = parts.hostname or ""
    if parts.scheme not in ("http", "https") or not host:
        return False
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
    elif q.kind == "history_update":
        if not q.history_evidence:
            err("history_update needs at least one history quote")
        if q.evidence_snippets or q.sources:
            err("history_update cannot cite external sources")
    elif not q.evidence_snippets:
        err("context_enriching needs at least one evidence pair")
    if q.kind != "history_update" and q.history_evidence:
        err("history_evidence is only for history_update")
    if not q.clinical_rationale.strip():
        err("clinical_rationale is empty")
    for transcript in q.history_evidence:
        msg = messages_by_id.get(transcript.message_id)
        if msg is None or msg.role != "user" or msg.timestamp is None:
            err(f"history quote must cite a dated patient message {transcript.message_id!r}")
        elif not quote_in(msg.text, transcript.quote):
            err(f"history quote not in message {transcript.message_id!r}")
    for transcript, external in q.evidence_snippets:
        msg = messages_by_id.get(transcript.message_id)
        if msg is None or not quote_in(msg.text, transcript.quote):
            err(f"patient quote not in message {transcript.message_id!r}")
        if not _allowed(external.source_url):
            err(f"{external.source_url!r} is not an allowlisted http(s) URL")
        # A URL may have been fetched more than once: any snapshot may hold the quote.
        pages = [p for p in fetched_pages if p.url == external.source_url]
        if not any(quote_in(p.text, external.quote) for p in pages):
            err(f"external quote not in fetched page {external.source_url}")
    if q.answer_type == "choice" and not {NOT_SURE, PREFER_NOT} <= set(q.choices or []):
        err(f"choice question needs {NOT_SURE!r} and {PREFER_NOT!r}")
    if DIAGNOSIS.search(" ".join([q.text, *(q.choices or [])]).lower()):
        err("names a diagnosis")
    return errors


def fit_to_form(q: FollowUpQuestion, inputs: dict[str, FieldInput]) -> FollowUpQuestion | None:
    """A form-filling question answers the way its target fields say (SPEC §3[D]), or is dropped (None).
    Checklist fields get the form's options; fields the form does not describe impose nothing."""
    specs = [inputs[f] for f in q.target_field_ids if f in inputs]
    if q.kind != "form_filling" or not specs:
        return q
    if any(s.choices for s in specs):
        if not all(s.choices for s in specs):
            return None  # a checklist and a narrative cannot share one input
        options = dict.fromkeys(c for s in specs for c in s.choices)
        return q.model_copy(update={
            "answer_type": "choice", "multiple": True,
            "choices": [*options, NONE_OF_THESE, NOT_SURE, PREFER_NOT],
        })
    allowed = set.intersection(*(set(s.answer_types) for s in specs))
    return q.model_copy(update={"choices": None}) if q.answer_type in allowed else None


def _sensitive(q: FollowUpQuestion) -> bool:
    return bool(SENSITIVE.search(q.text.lower())) or any(GENITAL_FIELD in f for f in q.target_field_ids)


def order_batch(questions: list[FollowUpQuestion]) -> list[FollowUpQuestion]:
    """Drops a question whose gap an earlier question already targets (first in delivery order wins),
    then sorts easy questions first by priority and sensitive topics last."""
    claimed: set[str] = set()
    kept = []
    for q in questions:
        if claimed & set(q.target_field_ids):
            continue
        claimed |= set(q.target_field_ids)
        kept.append(q)
    return sorted(kept, key=lambda q: (_sensitive(q), q.priority))
