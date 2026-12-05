"""Generate a grounded intake question round from selected, validated input."""

import logging
from collections import Counter
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Literal

import httpx2 as httpx

from .. import llm
from ..config import Settings
from ..models import AnswerStatus, ClinicalFact, Contract, FollowUpQuestion, Gap, Role, SourceMessage
from ..tools import clinical_tables, web_search
from ..validators.grounding import validate_questions

logger = logging.getLogger(__name__)

# shortcut: use fixed public terms until a reviewed clinical topic vocabulary is available.
ResearchTopic = Literal["headache", "cough", "dizziness", "fatigue", "abdominal pain", "back pain"]


class QuestionInput(Contract):
    gaps: list[Gap]
    facts: list[ClinicalFact]
    messages: list[SourceMessage]
    chief_complaint: str
    research_topic: ResearchTopic | None = None


class ResearchReplay(Contract):
    search_results: dict[str, object]
    pages: dict[str, str]
    clinical_table_response: bytes

    def page_client(self) -> httpx.Client:
        def respond(request: httpx.Request) -> httpx.Response:
            body = self.pages.get(str(request.url))
            if body is None:
                return httpx.Response(404)
            return httpx.Response(200, text=body, headers={"content-type": "text/html; charset=utf-8"})

        return httpx.Client(transport=httpx.MockTransport(respond))


class QuestionContext(Contract):
    gaps: list[Gap]
    facts: list[ClinicalFact]
    chief_complaint: str
    patient_excerpts: dict[str, list[str]]
    fetched_pages: dict[str, str]
    clinical_terms: list[str]


class QuestionCandidates(Contract):
    questions: list[Any]


class QuestionRound(Contract):
    questions: list[FollowUpQuestion]
    raw_count: int
    answer_options: dict[AnswerStatus, str] = {
        AnswerStatus.DONT_KNOW: "Not sure",
        AnswerStatus.PREFER_NOT_TO_SAY: "Prefer not to say",
    }


def _research(
    topic: ResearchTopic,
    *,
    settings: Settings | None,
    budget: llm.Budget | None,
    replay: ResearchReplay | None,
) -> tuple[dict[str, str], list[str]]:
    pages = {}
    try:
        options = {"replay": replay.search_results, "cache": web_search.SearchCache()} if replay else {}
        results = web_search.search(f"{topic} symptoms history", settings=settings, budget=budget, **options)
    except web_search.ResearchError:
        logger.warning("Question research search failed")
        results = ()
    with (replay.page_client() if replay else nullcontext()) as client:
        for result in results[:2]:
            try:
                page = web_search.fetch(result.url, client=client)
                pages[page.url] = page.text
            except web_search.ResearchError:
                logger.warning("Question research page fetch failed")

    try:
        if replay is None:
            matches = clinical_tables.search("conditions", topic)
        else:
            matches = clinical_tables.search(
                "conditions", topic, fetch=lambda url, timeout: replay.clinical_table_response,
                use_cache=False,
            )
    except clinical_tables.ClinicalTableError:
        logger.warning("Question research clinical table lookup failed")
        matches = ()
    return pages, [match.display for match in matches]


def run_question_generation(
    input: QuestionInput,
    *,
    settings: Settings | None = None,
    replay: Path | None = None,
    research_replay: ResearchReplay | None = None,
    record: Path | None = None,
    synthetic: bool = False,
    budget: llm.Budget | None = None,
    max_input_tokens: int | None = None,
    max_output_tokens: int = 4096,
) -> QuestionRound:
    gaps = [gap for gap in input.gaps if gap.terminal_answer_status is None]
    counts = Counter(message.id for message in input.messages)
    messages = {
        message.id: message for message in input.messages
        if message.role == Role.USER and counts[message.id] == 1
    }
    excerpts: dict[str, list[str]] = {}
    for fact in input.facts:
        for evidence in fact.evidence:
            message = messages.get(evidence.message_id)
            if message and message.chat_id == evidence.chat_id and evidence.quote in message.text:
                quotes = excerpts.setdefault(message.id, [])
                if evidence.quote not in quotes:
                    quotes.append(evidence.quote)

    pages, terms = {}, []
    if excerpts and input.research_topic is not None:
        if replay is not None and research_replay is None:
            raise ValueError("Question completion replay requires offline research responses")
        pages, terms = _research(
            input.research_topic, settings=settings, budget=budget, replay=research_replay,
        )
    if not gaps and not pages:
        return QuestionRound(questions=[], raw_count=0)

    context = QuestionContext(
        gaps=gaps, facts=input.facts, chief_complaint=input.chief_complaint,
        patient_excerpts=excerpts, fetched_pages=pages, clinical_terms=terms,
    )
    candidates = llm.complete(
        "question_generation", context, QuestionCandidates,
        settings=settings, replay=replay, record=record, synthetic=synthetic, budget=budget,
        max_input_tokens=max_input_tokens, max_output_tokens=max_output_tokens,
    )
    questions, _ = validate_questions(
        candidates.questions, open_gaps={gap.field_id for gap in gaps},
        messages={key: message.text for key, message in messages.items()},
        fetched_pages=pages, is_allowed_url=web_search.is_allowed_url,
    )
    return QuestionRound(questions=questions, raw_count=len(candidates.questions))
