"""[E] Follow-up questions that close gaps and add clinical context (SPEC §3[E], §3[F])."""
import hashlib
import json
import logging
import os
import re
from collections.abc import Iterable, Mapping
from typing import Literal

from pydantic import BaseModel

from app import llm
from app.models import FetchedPage, FollowUpQuestion, QuestionGenIn, QuestionGenOut

BATCH = 5
log = logging.getLogger(__name__)


class TableIn(BaseModel):
    table: Literal["conditions", "icd10cm", "rxterms"]
    term: str  # clinical terms only


def _tools(web) -> list[llm.Tool]:
    from app.tools import clinical_tables, web_search

    def lookup(args: TableIn):
        # shortcut: reuses WebSearch's private PHI list; make it public when B6 is next touched.
        if any(banned in web_search._words(args.term) for banned in web._banned):
            raise web_search.PHIQueryError("term contains patient details; use clinical terms only")
        return clinical_tables.search(args.table, args.term)

    return [
        web.tool,
        llm.Tool(
            name="clinical_tables",
            description="NLM autocomplete for conditions, ICD-10-CM codes and drug names. Clinical terms only.",
            input_model=TableIn,
            run=lookup,
        ),
    ]


def _pages_path(input: QuestionGenIn):
    """Replay skips tools, so the pages a recorded run fetched are kept beside its cassette."""
    digest = hashlib.sha256(input.model_dump_json().encode()).hexdigest()
    return llm.CASSETTES / "question_gen" / f"{digest}.pages.json"


def _ask_model(input: QuestionGenIn, patient_details) -> tuple[list[FollowUpQuestion], list[FetchedPage]]:
    from app.tools import web_search

    web = web_search.WebSearch(patient_details)
    out = llm.complete("question_gen", input, QuestionGenOut, tools=_tools(web))
    mode = os.environ.get("UPTAKE_LLM_MODE", "live")
    path = _pages_path(input)
    if mode == "replay":
        saved = json.loads(path.read_text()) if path.exists() else []
        return out.questions, [FetchedPage.model_validate(p) for p in saved]
    if mode == "record":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps([p.model_dump(mode="json") for p in web.pages], indent=2))
    return out.questions, web.pages


def _words(text: str) -> str:
    """The orchestrator's re-ask normalization."""
    return " ".join(re.findall(r"\w+", text.lower()))


def generate(
    input: QuestionGenIn, patient_details: Mapping[str, object] | Iterable[object] = ()
) -> tuple[QuestionGenOut, int, int]:
    """(batch, candidates that passed every check, candidates proposed)."""
    from app import validators
    from app.intake_form import field_input

    inputs = {g.field_id: i for g in input.gaps if (i := field_input(g.field_id))}
    # Only the patient's own words may be quoted as the patient, so the rest is not sent.
    input = input.model_copy(update={
        "messages": [m for m in input.messages if m.role == "user"], "field_inputs": inputs,
    })
    candidates, pages = _ask_model(input, patient_details)
    messages = {m.id: m for m in input.messages}
    open_gaps = {g.field_id for g in input.gaps}

    valid, targeted = [], set()
    seen = {_words(q.text) for q in input.asked}
    for n, q in enumerate(sorted(candidates, key=lambda q: q.priority), len(input.asked) + 1):
        q = q.model_copy(update={
            "id": f"q{n}",
            "sources": list(dict.fromkeys(ext.source_url for _, ext in q.evidence_snippets)),
        })
        fields = set(q.target_field_ids)
        fitted = validators.fit_to_form(q, inputs)
        # Reasons are fixed strings: validator errors quote model output, which must not reach logs.
        if fitted is None:
            reason = "answer type does not fit its form fields"
        elif validators.check_question(fitted, open_gaps, messages, pages):
            reason = "failed grounding or wording checks"
        elif not fields <= open_gaps:
            reason = "target is not an open gap"
        elif fields & targeted:
            reason = "gap already targeted this round"
        elif _words(q.text) in seen:
            reason = "repeats an earlier question"
        else:
            reason = None
        if reason:
            log.warning("dropped %s (%s): %s", q.id, q.kind, reason)
            continue
        q = fitted
        targeted |= fields
        seen.add(_words(q.text))
        valid.append(q)

    log.info("question_gen pre-filter: %d/%d passed", len(valid), len(candidates))
    batch = validators.order_batch(valid[:BATCH])  # cap by priority first: ordering moves sensitive last
    return QuestionGenOut(questions=batch), len(valid), len(candidates)


def run_question_gen(
    input: QuestionGenIn, *, patient_details: Mapping[str, object] | Iterable[object] = ()
) -> QuestionGenOut:
    """`patient_details` (name, dob) never reaches the model; searches containing it are rejected."""
    return generate(input, patient_details)[0]
