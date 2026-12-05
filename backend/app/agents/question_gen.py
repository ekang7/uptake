"""Generate a grounded intake question round from selected, validated input."""

import logging
import re
from collections import Counter
from contextlib import nullcontext
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Literal

import httpx2 as httpx
from pydantic import Field, RootModel, StrictInt, ValidationError

from .. import llm
from ..config import Settings
from ..models import (
    AnswerStatus, AnswerType, ClinicalFact, Contract, ExternalSourceSnippet, FactCategory, FollowUpQuestion, Gap,
    PatientTranscriptSnippet, Role, SourceMessage,
)
from ..tools import clinical_tables, web_search
from ..validators.grounding import validate_questions

logger = logging.getLogger(__name__)
ROUND_SIZE = 5

# shortcut: use fixed public terms until a reviewed clinical topic vocabulary is available.
ResearchTopic = Literal[
    "rash", "itching", "skin lesions", "acne",
    "headache", "cough", "dizziness", "fatigue", "abdominal pain", "back pain",
]

# Clinical Tables also returns entries whose entire name is an ordinary symptom.
_SYMPTOM_TERMS = {"rash", "itching", "skin lesions", "headache", "cough", "dizziness", "fatigue", "abdominal pain", "back pain"}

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


class IndexedQuestionContext(QuestionContext):
    patient_excerpts: dict[str, PatientTranscriptSnippet]
    fetched_pages: dict[str, ExternalSourceSnippet]


class CitationPair(Contract):
    patient_id: str
    passage_id: str


class FormTarget(Contract):
    gap_index: StrictInt


class QuestionDraft(Contract):
    id: str
    text: str
    answer_type: AnswerType
    choices: list[str] | None = None
    clinical_rationale: str
    priority: StrictInt = Field(ge=1, le=5)
    grounding: FormTarget | CitationPair


class FormQuestionDraft(QuestionDraft):
    grounding: FormTarget


class PlannedCandidates(RootModel[dict[str, Any]]):
    pass


class QuestionToolResult(Contract):
    context_or_form: QuestionDraft | None
    form_1: FormQuestionDraft | None
    form_2: FormQuestionDraft | None
    form_3: FormQuestionDraft | None
    form_4: FormQuestionDraft | None


class FiveFormQuestions(Contract):
    form_1: FormQuestionDraft
    form_2: FormQuestionDraft
    form_3: FormQuestionDraft
    form_4: FormQuestionDraft
    form_5: FormQuestionDraft


def _bound_question_schema(context: IndexedQuestionContext, *, five_forms: bool = False) -> dict | None:
    schema = (FiveFormQuestions if five_forms else QuestionToolResult).model_json_schema()
    definitions = schema["$defs"]
    branches = []
    if context.gaps:
        definitions["FormTarget"]["properties"]["gap_index"]["enum"] = list(range(len(context.gaps)))
        if five_forms:
            # The per-round validator checks target uniqueness across the five slots.
            return schema
        branches.append({"$ref": "#/$defs/FormTarget"})
    else:
        for name in schema["properties"]:
            if name != "context_or_form":
                schema["properties"][name] = {"type": "null"}
    if context.patient_excerpts and context.fetched_pages:
        properties = definitions["CitationPair"]["properties"]
        properties["patient_id"]["enum"] = list(context.patient_excerpts)
        properties["passage_id"]["enum"] = list(context.fetched_pages)
        branches.append({"$ref": "#/$defs/CitationPair"})
    if not branches:
        return None
    definitions["QuestionDraft"]["properties"]["grounding"] = {"anyOf": branches}
    return schema


def _resolve_citations(raw: Any, context: IndexedQuestionContext, slot: str, offered_slots: dict) -> Any:
    try:
        if slot not in offered_slots:
            raise KeyError(slot)
        draft = (QuestionDraft if slot == "context_or_form" else FormQuestionDraft).model_validate(raw)
        base = draft.model_dump(exclude={"grounding"})
        if isinstance(draft.grounding, FormTarget):
            index = draft.grounding.gap_index
            if not 0 <= index < len(context.gaps):
                raise KeyError(index)
            return base | {"kind": "form_filling", "target_field_ids": [context.gaps[index].field_id],
                           "evidence_snippets": [], "sources": []}
        patient = context.patient_excerpts[draft.grounding.patient_id]
        source = context.fetched_pages[draft.grounding.passage_id]
        return base | {"kind": "context_enriching", "target_field_ids": [],
                       "evidence_snippets": [[patient, source]], "sources": [source.source_url]}
    except (ValidationError, KeyError):
        # Keep malformed IDs so the validator detects collisions across the entire batch.
        return {"id": raw.get("id")} if isinstance(raw, dict) else raw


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


class _PagePassages(HTMLParser):
    """Collect verbatim text nodes from article paragraphs and lists."""

    def __init__(self):
        super().__init__(convert_charrefs=False)
        # shortcut: unclosed article paragraphs can admit nearby link text; every excerpt stays literal.
        self.passage_depth = 0
        self.skipped = 0
        self.passages: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "nav", "header", "footer", "template"):
            self.skipped += 1
        elif tag in ("p", "li"):
            self.passage_depth += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style", "nav", "header", "footer", "template"):
            self.skipped = max(0, self.skipped - 1)
        elif tag in ("p", "li"):
            self.passage_depth = max(0, self.passage_depth - 1)

    def handle_data(self, data):
        text = data.strip()
        if self.passage_depth and not self.skipped and len(text) >= 15:
            self.passages.append(text[:500])


def _page_excerpts(pages: dict[str, str], topic: str) -> dict[str, list[str]]:
    result = {}
    for url, html in pages.items():
        parser = _PagePassages()
        try:
            parser.feed(html)
            parser.close()
        except (AssertionError, ValueError):
            continue
        passages = list(dict.fromkeys(parser.passages))
        passages.sort(key=lambda passage: topic.casefold() not in passage.casefold())
        if passages:
            result[url] = passages[:12]
    return result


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
    legacy = replay is not None and llm.has_replay_fixture("question_generation", context, QuestionCandidates, replay)
    options = dict(settings=settings, replay=replay, record=record, synthetic=synthetic, budget=budget,
                   max_input_tokens=max_input_tokens, max_output_tokens=max_output_tokens)
    if legacy:
        candidates = llm.complete("question_generation", context, QuestionCandidates, **options)
        records = candidates.questions
    else:
        patient_options = [
            PatientTranscriptSnippet(message_id=message_id, quote=quote)
            for message_id, quotes in excerpts.items() for quote in quotes
        ]
        page_options = [
            ExternalSourceSnippet(source_url=url, quote=passage)
            for url, passages in _page_excerpts(pages, input.research_topic or "").items() for passage in passages
        ]
        indexed = IndexedQuestionContext(
            gaps=gaps, facts=input.facts, chief_complaint=input.chief_complaint, clinical_terms=terms,
            patient_excerpts={f"p{i}": item for i, item in enumerate(patient_options)},
            fetched_pages={f"w{i}": item for i, item in enumerate(page_options)},
        )
        five_forms = len({gap.field_id for gap in gaps}) >= ROUND_SIZE and not (patient_options and page_options)
        if five_forms and replay is not None and llm.has_replay_fixture(
            "question_generation", indexed, PlannedCandidates, replay, prompt_name="question_intake",
        ) and not llm.has_replay_fixture(
            "question_generation", indexed, PlannedCandidates, replay, prompt_name="question_form_round",
        ):
            five_forms = False
        schema = _bound_question_schema(indexed, five_forms=five_forms)
        if schema is None:
            return QuestionRound(questions=[], raw_count=0)
        candidates = llm.complete("question_generation", indexed, PlannedCandidates, **options,
                                  prompt_name="question_form_round" if five_forms else "question_intake",
                                  strict_tool=True, tool_schema=schema)
        records = [
            _resolve_citations(candidates.root[slot], indexed, slot, schema["properties"])
            for slot in sorted(candidates.root, key=lambda slot: (slot == "context_or_form", slot))
            if candidates.root[slot] is not None
        ]
    conditions = {
        _words(term) for term in [
            *terms, *(fact.name for fact in input.facts if fact.category == FactCategory.CONDITION),
        ]
    }
    blocked = [_UNSAFE_WORDING, *(re.escape(term) for term in sorted(conditions - _SYMPTOM_TERMS - {""}))]
    unsafe_patient_text = re.compile(r"\b(?:" + "|".join(blocked) + r")\b")
    questions, _ = validate_questions(
        records, open_gaps={gap.field_id for gap in gaps},
        messages=excerpts, fetched_pages=pages, is_allowed_url=web_search.is_allowed_url,
        is_allowed_patient_text=lambda text: unsafe_patient_text.search(_words(text)) is None,
    )
    return QuestionRound(questions=questions, raw_count=len(records))
