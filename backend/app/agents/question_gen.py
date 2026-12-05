"""Generate a grounded intake question round from selected, validated input."""

import logging
import re
from collections import Counter
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Literal

import httpx2 as httpx

from .. import llm
from ..config import Settings
from ..models import (
    AnswerStatus, ClinicalFact, Contract, FactCategory, FollowUpQuestion, Gap, Role, SourceMessage,
)
from ..tools import clinical_tables, web_search
from ..validators.grounding import validate_questions

logger = logging.getLogger(__name__)

# shortcut: use fixed public terms until a reviewed clinical topic vocabulary is available.
ResearchTopic = Literal[
    "rash", "itching", "skin lesions", "acne",
    "headache", "cough", "dizziness", "fatigue", "abdominal pain", "back pain",
]

# shortcut: block common unsafe phrasing and known condition names until clinician-reviewed language checks exist.
_UNSAFE_WORDING = (
    r"diagnos(?:e|es|ed|ing|is|tic)|prescrib(?:e|es|ed|ing)|prescription|"
    r"(?:might|may|could) (?:have|be|indicate|suggest)|"
    r"(?:you should|i recommend|try|consider) (?:take|taking|start|starting|use|using|apply|applying)|"
    r"(?:should|need to) (?:stop|increase|reduce|decrease)|"
    r"recommended (?:treatment|medication|dose)|tumou?r|melanoma|cancer"
)


def _words(text: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", text.casefold()))



class QuestionInput(Contract):
    gaps: list[Gap]
    facts: list[ClinicalFact]
    messages: list[SourceMessage]
    chief_complaint: str
    research_topic: ResearchTopic | None = None


class ResearchReplay(Contract):
    search_results: dict[str, object]
    pages: dict[str, str]
    clinical_table_response: bytes | dict[ResearchTopic, bytes]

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


class QuestionToolResult(Contract):
    questions: list[FollowUpQuestion]


class QuestionRound(Contract):
    questions: list[FollowUpQuestion]
    raw_count: int
    answer_options: dict[AnswerStatus, str] = {
        AnswerStatus.DONT_KNOW: "Not sure",
        AnswerStatus.PREFER_NOT_TO_SAY: "Prefer not to say",
    }

    @property
    def rejected_count(self) -> int:
        return self.raw_count - len(self.questions)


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
            response = replay.clinical_table_response
            if isinstance(response, dict):
                if topic not in response:
                    raise ValueError(f"No clinical table replay for topic {topic}")
                response = response[topic]
            matches = clinical_tables.search("conditions", topic, fetch=lambda url, timeout: response, use_cache=False)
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
        if research_replay is None and (replay is not None or (synthetic and budget is None)):
            raise ValueError("Question generation requires offline research responses in replay or unbudgeted synthetic mode")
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
        "question_generation", context, QuestionCandidates, tool_schema=QuestionToolResult.model_json_schema(),
        settings=settings, replay=replay, record=record, synthetic=synthetic, budget=budget,
        max_input_tokens=max_input_tokens, max_output_tokens=max_output_tokens,
    )
    conditions = {
        _words(term) for term in [
            *terms, *(fact.name for fact in input.facts if fact.category == FactCategory.CONDITION),
        ]
    }
    blocked = [_UNSAFE_WORDING, *(re.escape(term) for term in sorted(conditions - {""}))]
    unsafe_patient_text = re.compile(r"\b(?:" + "|".join(blocked) + r")\b")
    questions, rejected = validate_questions(
        candidates.questions, open_gaps={gap.field_id for gap in gaps},
        messages=excerpts, fetched_pages=pages, is_allowed_url=web_search.is_allowed_url,
        is_allowed_patient_text=lambda text: unsafe_patient_text.search(_words(text)) is None,
    )
    return QuestionRound(questions=questions, raw_count=len(questions) + len(rejected))
