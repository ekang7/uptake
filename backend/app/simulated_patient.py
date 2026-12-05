"""Run the interactive intake API against frozen synthetic patient answers."""

from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal

import httpx2 as httpx
from pydantic import BaseModel

from . import llm
from .agents.question_gen import ResearchReplay
from .api import INTAKE_PATH, PatientState, Review, create_app
from .auth import Identity
from .config import Settings
from .db import MemoryDatabase
from .intake_form import load_intake_form
from .models import (
    Answer,
    AnswerStatus,
    AnswerType,
    Contract,
    FactEvidence,
    FieldId,
    FollowUpQuestion,
    Role,
    SessionState,
    Source,
)
from .orchestrator import (
    ANSWER_OPTIONS,
    MAX_QUESTIONS,
    MAX_ROUNDS,
    ROUND_SIZE,
    AnswerBatch,
    InteractiveIntake,
    Orchestrator,
    SubmittedAnswer,
)

type Value = str | bool | int | float


class FrozenField(BaseModel):
    expected: Literal["known", "gap"]
    answer_status: AnswerStatus
    answer: Value | None = None
    source: Literal["synthea", "overlay", "transcript"] | None = None
    evidence: list[FactEvidence]


class Fixture(BaseModel):
    patient_id: str
    last_message_at: datetime
    exports: dict[str, str]
    fields: dict[FieldId, FrozenField]


class PatientQuestion(Contract):
    question_id: str
    text: str
    candidates: dict[FieldId, Value]


class PatientInput(Contract):
    questions: list[PatientQuestion]


class AnswerSelection(Contract):
    question_id: str
    field_id: FieldId | None


class PatientResponse(Contract):
    selections: list[AnswerSelection]


class PatientAnswer(Contract):
    submission: SubmittedAnswer
    field_id: FieldId | None = None
    source: Literal["synthea", "overlay", "transcript"] | None = None
    attempted: bool = False


_SKIP_TEXT = {label.casefold() for label in ANSWER_OPTIONS.values()} | {
    "i don't know", "don't know", "unknown", "n/a", "skip",
}


def _needs_own_words(question: FollowUpQuestion, value: Value) -> bool:
    return isinstance(value, str) and (
        question.answer_type == AnswerType.YES_NO
        or (question.answer_type == AnswerType.CHOICE and value not in (question.choices or []))
    )


def _compatible_value(question: FollowUpQuestion, field: FrozenField) -> Value | None:
    value = field.answer
    if field.answer_status != AnswerStatus.ANSWERED or field.source is None or value is None:
        return None
    if isinstance(value, str) and (not value.strip() or value.strip().casefold().rstrip(".!?") in _SKIP_TEXT):
        return None
    try:
        Orchestrator.answer_text(question, Answer(
            question_id=question.id, message_id="simulated", value=value, own_words=_needs_own_words(question, value),
        ))
    except ValueError:
        return None
    return value


def run_simulated_patient(
    questions: list[FollowUpQuestion], fields: dict[FieldId, FrozenField], *,
    open_fields: set[FieldId], settings: Settings, budget: llm.Budget | None = None, replay: Path | None = None,
    record: Path | None = None,
) -> list[PatientAnswer]:
    inputs = [
        PatientQuestion(question_id=q.id, text=q.text, candidates={
            field_id: value for field_id in q.target_field_ids
            if field_id in open_fields and field_id in fields and (value := _compatible_value(q, fields[field_id])) is not None
        })
        for q in questions
    ]
    request = PatientInput(questions=[q for q in inputs if q.candidates])
    if replay is not None and request.questions and not llm.has_replay_fixture(
        "simulated_patient", request, PatientResponse, replay,
    ):
        # Before the own-words control, incompatible structured fields offered no candidate.
        legacy = []
        for question, item in zip(questions, inputs, strict=True):
            candidates = {k: v for k, v in item.candidates.items() if not _needs_own_words(question, v)}
            if candidates:
                legacy.append(item.model_copy(update={"candidates": candidates}))
        previous = PatientInput(questions=legacy)
        if not legacy or llm.has_replay_fixture("simulated_patient", previous, PatientResponse, replay):
            request = previous
    eligible = {q.question_id: q.candidates for q in request.questions}
    selections = {}
    if eligible:
        response = llm.complete(
            "simulated_patient", request, PatientResponse,
            settings=settings, budget=budget, replay=replay, record=record, synthetic=True,
            max_output_tokens=1024,
        )
        selections = {choice.question_id: choice.field_id for choice in response.selections}
        if len(selections) != len(response.selections) or selections.keys() != eligible.keys():
            raise llm.CompletionError("Simulated patient must select once per eligible question")

    answers = []
    for question in questions:
        field_id = selections.get(question.id)
        value = eligible.get(question.id, {}).get(field_id)
        if value is None:
            answers.append(PatientAnswer(
                submission=SubmittedAnswer(question_id=question.id, status=AnswerStatus.DONT_KNOW),
                attempted=field_id is not None,
            ))
        else:
            answers.append(PatientAnswer(
                submission=SubmittedAnswer(
                    question_id=question.id, value=value, own_words=_needs_own_words(question, value),
                ),
                field_id=field_id, source=fields[field_id].source, attempted=True,
            ))
    return answers


def initial_coverage(fixture: Fixture, intake: InteractiveIntake) -> set[FieldId]:
    if intake.state == SessionState.ESCALATED:
        return set()
    transcript = {(msg.chat_id, msg.id): msg.text for msg in intake.transcript}
    return {
        field_id for field_id, field in fixture.fields.items()
        if field.expected == "known" and field.evidence
        and all(cite.quote in transcript.get((cite.chat_id, cite.message_id), "") for cite in field.evidence)
        and any(
            (actual.chat_id, actual.message_id) == (expected.chat_id, expected.message_id)
            and (actual.quote in expected.quote or expected.quote in actual.quote)
            and actual.quote in transcript.get((actual.chat_id, actual.message_id), "")
            for actual in intake.sufficient_evidence.get(field_id, [])
            for expected in field.evidence
        )
    }


def open_fields(intake: InteractiveIntake) -> set[FieldId]:
    return {gap.field_id for gap in intake.gaps if gap.terminal_answer_status is None}


def supported_answers(
    fixture: Fixture, before: InteractiveIntake, after: InteractiveIntake, batch: list[PatientAnswer],
) -> list[FieldId]:
    if after.state == SessionState.ESCALATED:
        return []
    questions = {question.id: question for question in before.batches[-1]}
    saved_answers = {answer.question_id: answer for answer in after.answers[len(before.answers):]}
    portal = {message.id: message for message in after.messages[len(before.messages):]
              if message.source == Source.UPTAKE and message.role == Role.USER}
    newly_closed = open_fields(before) - {gap.field_id for gap in after.gaps}
    supported = []
    for answer in batch:
        field_id = answer.field_id
        submitted = answer.submission
        question = questions.get(submitted.question_id)
        saved = saved_answers.get(submitted.question_id)
        if field_id is None or field_id not in newly_closed or question is None or saved is None:
            continue
        field = fixture.fields.get(field_id)
        if (
            field_id not in question.target_field_ids or field is None or answer.source != field.source
            or submitted.status != AnswerStatus.ANSWERED or saved.status != submitted.status
            or saved.own_words != submitted.own_words
            or type(saved.value) is not type(submitted.value) or type(submitted.value) is not type(field.answer)
            or saved.value != submitted.value or submitted.value != _compatible_value(question, field)
        ):
            continue
        message = portal.get(saved.message_id)
        if message is not None and message.text == Orchestrator.answer_text(question, saved) and any(
            cite.chat_id == message.chat_id and cite.message_id == message.id and cite.quote in message.text
            for cite in after.sufficient_evidence.get(field_id, [])
        ):
            supported.append(field_id)
    return supported


def fixture_export(root: Path, fixture: Fixture) -> Path:
    for provider in ("chatgpt", "claude"):
        if provider in fixture.exports:
            path = (root / fixture.exports[provider]).resolve()
            if not path.is_relative_to(root.resolve()):
                raise ValueError("Export path must be inside the fixture directory")
            if path.is_file():
                return path
    raise ValueError(f"{fixture.patient_id} needs an existing ChatGPT or Claude export")


async def evaluate_loop(
    fixtures_dir: Path, labels_dir: Path, *, settings: Settings,
    budget: llm.Budget | None = None, replay: Path | None = None, record: Path | None = None,
    research_replay: ResearchReplay | None = None,
) -> dict:
    if replay is None and (budget is None or budget.limit_usd > 100):
        raise ValueError("Live intake evaluation requires one shared budget capped at $100")
    if record is not None and record.exists() and (not record.is_dir() or any(record.iterdir())):
        raise ValueError("Intake evaluation recording requires a new or empty directory")

    targets = load_intake_form().target_fields
    fixtures = [Fixture.model_validate_json(path.read_bytes()) for path in sorted(labels_dir.glob("*.json"))]
    if not fixtures or len({fixture.patient_id for fixture in fixtures}) != len(fixtures):
        raise ValueError("Expected at least one uniquely identified fixture")
    for fixture in fixtures:
        if fixture.fields.keys() != targets.keys():
            raise ValueError(f"{fixture.patient_id} must label every target field exactly once")
    rows = {}
    exports = {fixture.patient_id: fixture_export(fixtures_dir, fixture) for fixture in fixtures}
    for fixture in fixtures:
        export = exports[fixture.patient_id]
        before = budget.spent_usd if budget else Decimal(0)
        repository = MemoryDatabase()
        identity = Identity("00000000-0000-4000-8000-000000000001")
        app = create_app(
            test_repository=repository, settings=settings, budget=budget, replay=replay, record=record,
            research_replay=research_replay, screened_at=fixture.last_message_at,
            test_identities={"synthetic-evaluation": identity},
        )
        answers = []
        credited_count = 0
        batch = []
        covered = set()
        questions_asked = rounds = 0
        questions_to_completion = None
        intake = None
        error = None
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test", headers={"Authorization": "Bearer synthetic-evaluation"},
        ) as client:
            response = await client.post(INTAKE_PATH, content=export.read_bytes(), headers={
                "content-type": "application/octet-stream",
            })
            if response.is_success:
                review = Review.model_validate(response.json())
                endpoint = f"{INTAKE_PATH}/{review.session_id}"
                selection = [chat.chat_id for chat in review.conversations if chat.relevant]
                response = await client.post(f"{endpoint}/state", json={"chat_ids": selection})
                while response.is_success:
                    state = PatientState.model_validate(response.json())
                    prior = intake
                    intake = InteractiveIntake.model_validate(
                        repository.intake_data(identity.id, review.session_id, "intake")
                    )
                    if prior is None:
                        covered = initial_coverage(fixture, intake)
                    elif intake.state == SessionState.ESCALATED:
                        covered.clear()
                    else:
                        credited = supported_answers(fixture, prior, intake, batch)
                        credited_count += len(credited)
                        covered.update(credited)
                        covered.difference_update(gap.field_id for gap in intake.gaps)
                    if questions_to_completion is None and len(covered) * 10 >= len(targets) * 9:
                        questions_to_completion = questions_asked
                    if state.state != SessionState.QUESTIONING:
                        break
                    rounds += 1
                    questions_asked += len(state.questions)
                    if rounds > MAX_ROUNDS or questions_asked > MAX_QUESTIONS or len(state.questions) > ROUND_SIZE:
                        raise ValueError("Interactive intake exceeded its question budget")
                    try:
                        batch = run_simulated_patient(
                            intake.batches[-1], fixture.fields, open_fields=open_fields(intake),
                            settings=settings, budget=budget,
                            replay=replay, record=record,
                        )
                    except llm.CompletionError as failure:
                        error = str(failure)
                        break
                    answers.extend(batch)
                    payload = AnswerBatch(round=state.round, answers=[answer.submission for answer in batch])
                    response = await client.post(f"{endpoint}/answers", json=payload.model_dump(mode="json"))
            if not response.is_success:
                error = f"Intake API returned HTTP {response.status_code}"

        row = {
            "fields": {field_id: field_id in covered for field_id in targets},
            "covered_fields": len(covered),
            "target_fields": len(targets),
            "coverage": len(covered) / len(targets),
            "supported_answers": credited_count,
            "attempted_answers": sum(answer.attempted for answer in answers),
            "abstentions": sum(answer.submission.status != AnswerStatus.ANSWERED for answer in answers),
            "questions_asked": questions_asked,
            "questions_to_completion": questions_to_completion,
            "rounds": rounds,
            "spent_usd": float(budget.spent_usd - before) if budget else None,
            "state": intake.state if intake else None,
            "error": error,
        }
        row["answer_correctness"] = (
            row["supported_answers"] / row["attempted_answers"] if row["attempted_answers"] else None
        )
        rows[fixture.patient_id] = row
    totals = {key: sum(row[key] for row in rows.values()) for key in (
        "covered_fields", "target_fields", "supported_answers", "attempted_answers", "abstentions",
        "questions_asked", "rounds",
    )}
    completed = [row["questions_to_completion"] for row in rows.values() if row["questions_to_completion"] is not None]
    within_budget = budget is None or budget.spent_usd <= budget.limit_usd
    return totals | {
        "fixtures": rows,
        "fixture_count": len(rows),
        "coverage": totals["covered_fields"] / totals["target_fields"],
        "answer_correctness": (
            totals["supported_answers"] / totals["attempted_answers"] if totals["attempted_answers"] else None
        ),
        "fixtures_reaching_completion": len(completed),
        "mean_questions_to_completion": sum(completed) / len(completed) if completed else None,
        "spent_usd": float(budget.spent_usd) if budget else None,
        "budget_usd": float(budget.limit_usd) if budget else None,
        "within_budget": within_budget if budget else None,
        "acceptance_passed": within_budget and all(
            row["coverage"] >= 0.9 and row["state"] == SessionState.RENDERED and row["error"] is None
            for row in rows.values()
        ),
    }
