"""Deterministic transitions for an interactive intake."""

import re
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, get_args

from pydantic import Field

from .agents.completeness import CompletenessInput, run_completeness
from .agents.extractor import ExtractionInput, run_extraction
from .agents.question_gen import ROUND_SIZE, QuestionInput, ResearchReplay, ResearchTopic, run_question_generation
from .agents.reconciler import ReconciliationInput, ReconciliationMatches, ReconciliationResult, run_reconciliation
from .agents.safety import escalation_messages, run_safety
from .agents.summarizer import SummarizationInput, run_summarization
from .config import Settings
from .ingest.portal import portal_message
from .llm import Budget, has_replay_fixture
from .models import (
    Answer, AnswerStatus, AnswerType, ChatId, ClinicalFact, Contract, FactEvidence, FieldId, FollowUpQuestion,
    Gap, OwnWords, QuestionKind, Role, SafetyResult, SafetyStatus, SessionState, SourceMessage,
)
from .outputs import IntakeOutput
from .pipeline import ProcessedSelection

MAX_ROUNDS = 4
MAX_QUESTIONS = 20
# Allow for the search wrapper's worst-case reservation before question generation.
RESEARCH_ROUND_USD = Decimal("10")
RESEARCH_INPUT_USD = Decimal("8")
RESEARCH_OUTPUT_USD = Decimal("40")

ANSWER_OPTIONS = {
    AnswerStatus.DONT_KNOW: "Not sure",
    AnswerStatus.PREFER_NOT_TO_SAY: "Prefer not to say",
    AnswerStatus.NOT_APPLICABLE: "Not applicable",
}


class SubmittedAnswer(Contract):
    question_id: Annotated[str, Field(min_length=1, max_length=128)]
    status: AnswerStatus = AnswerStatus.ANSWERED
    own_words: OwnWords = False
    value: str | bool | int | float | None = None


class AnswerBatch(Contract):
    round: Annotated[int, Field(strict=True, ge=1, le=MAX_ROUNDS)]
    answers: Annotated[list[SubmittedAnswer], Field(min_length=1, max_length=ROUND_SIZE)]


class InteractiveIntake(Contract):
    approved_at: datetime | None = None
    approved_by: str | None = None
    approved_digest: str | None = None
    selection: list[ChatId]
    state: SessionState
    transcript: list[SourceMessage]
    safety: SafetyResult
    facts: list[ClinicalFact] = Field(default_factory=list)
    messages: list[SourceMessage] = Field(default_factory=list)
    gaps: list[Gap] = Field(default_factory=list)
    sufficient_evidence: dict[FieldId, list[FactEvidence]] = Field(default_factory=dict)
    batches: list[list[FollowUpQuestion]] = Field(default_factory=list)
    answers: list[Answer] = Field(default_factory=list)
    result: IntakeOutput | None = None


class StaleBatch(ValueError):
    pass


class InvalidAnswer(ValueError):
    pass


class Orchestrator:
    def __init__(
        self, *, settings: Settings | None = None, replay: Path | None = None,
        screened_at: datetime | None = None, research_replay: ResearchReplay | None = None,
        budget: Budget | None = None,
        record: Path | None = None,
    ):
        self.research_replay = research_replay
        self.options = dict(settings=settings, replay=replay, budget=budget, record=record)
        self.synthetic = record is not None
        self.screened_at = screened_at

    def start(self, selection: list[ChatId], processed: ProcessedSelection) -> InteractiveIntake:
        intake = InteractiveIntake(
            selection=selection, state=processed.state, transcript=processed.messages, safety=processed.safety,
        )
        if intake.state == SessionState.ESCALATED:
            return intake
        assert processed.extraction is not None and processed.reconciliation is not None
        intake.facts = processed.extraction.facts
        return self._check(intake, processed.reconciliation)

    def submit(self, intake: InteractiveIntake, batch: AnswerBatch) -> InteractiveIntake:
        if intake.state != SessionState.QUESTIONING or batch.round != len(intake.batches):
            raise StaleBatch("This question batch is no longer active.")
        questions = intake.batches[-1]
        submitted = {answer.question_id: answer for answer in batch.answers}
        if len(submitted) != len(batch.answers) or submitted.keys() != {q.id for q in questions}:
            raise InvalidAnswer("Submit one answer for each question in the active batch.")

        intake = intake.model_copy(deep=True)
        intake.state = SessionState.ANSWERED
        now = self.screened_at or datetime.now(UTC)
        messages = []
        preceding_questions = {}
        used_ids = {message.id for message in intake.transcript + intake.messages}
        chat_id = "uptake-portal"
        used_chats = {message.chat_id for message in intake.transcript}
        while chat_id in used_chats:
            chat_id += "-portal"
        for question in questions:
            entry = submitted[question.id]
            message_id = f"portal-{question.id}"
            while message_id in used_ids:
                message_id += "-portal"
            used_ids.add(message_id)
            try:
                answer = Answer(**entry.model_dump(), message_id=message_id)
                text = self.answer_text(question, answer)
            except ValueError as error:
                raise InvalidAnswer("Answer does not match the question's input type.") from error
            messages.append(portal_message(chat_id, message_id, text, now))
            preceding_questions[message_id] = portal_message(
                chat_id, question.id, question.text, now,
            ).model_copy(update={"role": Role.ASSISTANT})
            intake.answers.append(answer)
        intake.messages.extend(messages)
        new_safety = run_safety(
            messages, screened_at=now, preceding_questions=preceding_questions, **self.options,
        )
        intake.safety.flags.extend(new_safety.flags)
        intake.state = SessionState.SCREENED
        if new_safety.status == SafetyStatus.ESCALATED:
            intake.state = SessionState.ESCALATED
            return intake

        extracted = run_extraction(ExtractionInput(messages=messages), synthetic=self.synthetic, **self.options)
        # Stable IDs keep later reconciliation and output replays reproducible.
        intake.facts.extend(
            fact.model_copy(update={"id": f"portal-fact-{batch.round}-{index}"})
            for index, fact in enumerate(extracted.facts)
        )
        intake.state = SessionState.EXTRACTED
        reconciliation = ReconciliationInput(facts=intake.facts)
        options = self.options.copy()
        if (record := options["record"]) is not None and has_replay_fixture(
            "reconciliation", reconciliation, ReconciliationMatches, record,
        ):
            # An answer batch can leave the reconciliation input unchanged.
            options.update(replay=record, record=None)
        reconciled = run_reconciliation(reconciliation, synthetic=self.synthetic, **options)
        return self._check(intake, reconciled)

    @staticmethod
    def answer_text(question: FollowUpQuestion, answer: Answer) -> str:
        if answer.own_words:
            if question.answer_type in (AnswerType.CHOICE, AnswerType.YES_NO) and isinstance(answer.value, str):
                return answer.value
            raise ValueError("Own words require a text response to a choice or yes/no question.")
        if answer.status != AnswerStatus.ANSWERED:
            return ANSWER_OPTIONS[answer.status]
        value = answer.value
        match question.answer_type:
            case AnswerType.YES_NO if type(value) is bool:
                return "Yes" if value else "No"
            case AnswerType.SCALE if type(value) in (int, float) and 0 <= value <= 10:
                return str(value)
            case AnswerType.DATE if isinstance(value, str):
                if date.fromisoformat(value).isoformat() == value:
                    return value
            case AnswerType.CHOICE if isinstance(value, str) and value in (question.choices or []):
                return value
            case AnswerType.FREE_TEXT if isinstance(value, str):
                return value
        raise ValueError("Answer does not match the question's input type.")

    def _check(self, intake: InteractiveIntake, reconciled: ReconciliationResult) -> InteractiveIntake:
        messages = intake.transcript + intake.messages
        history = [question for batch in intake.batches for question in batch]
        intake.sufficient_evidence.clear()
        intake.gaps = run_completeness(CompletenessInput(
            facts=reconciled.facts, contradictions=reconciled.contradictions,
            questions=history, answers=intake.answers, messages=intake.messages, transcript=intake.transcript,
        ), synthetic=self.synthetic, sufficient_evidence=intake.sufficient_evidence, **self.options)
        intake.state = SessionState.CHECKED
        slots_left = min(MAX_QUESTIONS - len(history), (MAX_ROUNDS - len(intake.batches)) * ROUND_SIZE)
        remaining = min(ROUND_SIZE, slots_left)
        open_gaps = [gap for gap in intake.gaps if gap.terminal_answer_status is None]
        if open_gaps and remaining > 0:
            asked_fields = {field for question in history for field in question.target_field_ids}
            unasked = [gap for gap in open_gaps if gap.field_id not in asked_fields]
            # Preserve first-round research. Reserve later slots when every one is needed for a new target.
            form_only = bool(history) and len(unasked) >= slots_left
            if form_only:
                open_gaps = unasked
            concerns = [
                fact.name for fact in reconciled.facts
                if fact.category in ("symptom", "condition") and fact.asserted_by == "patient"
                and fact.subject == "self" and not fact.negated
            ]
            topic = None
            options = self.options.copy()
            # An offline round can research only when the tool responses were recorded.
            if not form_only and (options["replay"] is None or self.research_replay is not None):
                topic = next((
                    term for concern in concerns for term in get_args(ResearchTopic)
                    if re.search(rf"\b{re.escape(term)}\b", concern, re.IGNORECASE)
                ), None)
            if topic is not None and options["replay"] is None and self.research_replay is None:
                if options["budget"] is None:
                    options["budget"] = Budget(RESEARCH_ROUND_USD, RESEARCH_INPUT_USD, RESEARCH_OUTPUT_USD)
                if options["settings"] is None:
                    options["settings"] = Settings()
            generated = run_question_generation(QuestionInput(
                gaps=open_gaps, facts=reconciled.facts, messages=messages,
                chief_complaint=concerns[0] if concerns else "", research_topic=topic,
            ), research_replay=self.research_replay, synthetic=self.synthetic, **options)
            available = {gap.field_id for gap in open_gaps}
            texts = {" ".join(question.text.casefold().split()) for question in history}
            batch = []
            for question in sorted(generated.questions, key=lambda item: item.priority):
                text = " ".join(question.text.casefold().split())
                targets = set(question.target_field_ids)
                if (
                    text in texts
                    or not targets <= available
                    or len(targets) != len(question.target_field_ids)
                    or (question.kind == QuestionKind.FORM_FILLING and not targets)
                ):
                    continue
                batch.append(question.model_copy(update={"id": f"q{len(intake.batches) + 1}-{len(batch) + 1}"}))
                texts.add(text)
                available.difference_update(targets)
                if len(batch) == remaining:
                    break
            if batch:
                intake.batches.append(batch)
                intake.state = SessionState.QUESTIONING
                return intake

        intake.state = SessionState.COMPLETE
        intake.result = run_summarization(SummarizationInput(
            facts=reconciled.facts, messages=messages, contradictions=reconciled.contradictions,
            open_gaps=intake.gaps, red_flags=intake.safety.flags,
        ), synthetic=self.synthetic, **self.options)
        intake.state = SessionState.RENDERED
        return intake
