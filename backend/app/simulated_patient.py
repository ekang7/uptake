"""Run the interactive intake API against frozen synthetic patient answers."""

from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal

import httpx2 as httpx
from pydantic import BaseModel

from . import llm
from .agents.question_gen import ResearchReplay
from .api import INTAKE_PATH, PatientState, Review, create_app, owner_key
from .config import Settings
from .db import MemoryDatabase
from .intake_form import load_intake_form
from .models import Answer, AnswerStatus, Contract, FactEvidence, FieldId, FollowUpQuestion, SessionState
from .orchestrator import ANSWER_OPTIONS, MAX_QUESTIONS, MAX_ROUNDS, ROUND_SIZE, AnswerBatch, InteractiveIntake, Orchestrator, SubmittedAnswer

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


def _compatible_value(question: FollowUpQuestion, field: FrozenField) -> Value | None:
    value = field.answer
    if field.answer_status != AnswerStatus.ANSWERED or field.source is None or value is None:
        return None
    if isinstance(value, str) and (not value.strip() or value.strip().casefold().rstrip(".!?") in _SKIP_TEXT):
        return None
    # shortcut: use exact values until fixtures provide separate structured answers.
    try:
        Orchestrator._answer_text(question, Answer(question_id=question.id, message_id="simulated", value=value))
    except ValueError:
        return None
    return value


def run_simulated_patient(
    questions: list[FollowUpQuestion], fields: dict[FieldId, FrozenField], *,
    settings: Settings, budget: llm.Budget | None = None, replay: Path | None = None,
    record: Path | None = None,
) -> list[PatientAnswer]:
    inputs = [
        PatientQuestion(question_id=q.id, text=q.text, candidates={
            field_id: value for field_id in (q.target_field_ids or sorted(fields))
            if field_id in fields and (value := _compatible_value(q, fields[field_id])) is not None
        })
        for q in questions
    ]
    eligible = {q.question_id: q for q in inputs if q.candidates}
    selections = {}
    if eligible:
        response = llm.complete(
            "simulated_patient", PatientInput(questions=list(eligible.values())), PatientResponse,
            settings=settings, budget=budget, replay=replay, record=record, synthetic=True,
            max_output_tokens=1024,
        )
        selections = {choice.question_id: choice.field_id for choice in response.selections}
        if len(selections) != len(response.selections) or selections.keys() != eligible.keys():
            raise llm.CompletionError("Simulated patient must select once per eligible question")

    answers = []
    for q in inputs:
        field_id = selections.get(q.question_id)
        value = q.candidates.get(field_id)
        if value is None:
            answers.append(PatientAnswer(
                submission=SubmittedAnswer(question_id=q.question_id, status=AnswerStatus.DONT_KNOW),
                attempted=field_id is not None,
            ))
        else:
            answers.append(PatientAnswer(
                submission=SubmittedAnswer(question_id=q.question_id, value=value),
                field_id=field_id, source=fields[field_id].source, attempted=True,
            ))
    return answers


def covered_fields(
    fixture: Fixture, intake: InteractiveIntake | None, answers: list[PatientAnswer],
) -> set[str]:
    if intake is None or intake.state == SessionState.ESCALATED:
        return set()
    closed = fixture.fields.keys() - {gap.field_id for gap in intake.gaps}
    transcript = {(msg.chat_id, msg.id): msg.text for msg in intake.transcript}
    known = {
        field_id for field_id, field in fixture.fields.items()
        if field.expected == "known" and field.evidence and all(
            cite.quote in transcript.get((cite.chat_id, cite.message_id), "") for cite in field.evidence
        )
    }
    submitted = {answer.question_id: answer for answer in intake.answers}
    supported = {
        answer.field_id for answer in answers
        if answer.field_id is not None and answer.submission.question_id in submitted
        and submitted[answer.submission.question_id].status == AnswerStatus.ANSWERED
        and submitted[answer.submission.question_id].value == answer.submission.value
    }
    return closed & (known | supported)


async def evaluate_loop(
    fixtures_dir: Path, labels_dir: Path, *, settings: Settings,
    budget: llm.Budget | None = None, replay: Path | None = None, record: Path | None = None,
    research_replay: ResearchReplay | None = None,
) -> dict:
    if replay is None and (budget is None or budget.limit_usd > 100):
        raise ValueError("Live intake evaluation requires one shared budget capped at $100")

    targets = load_intake_form().target_fields
    fixtures = [Fixture.model_validate_json(path.read_bytes()) for path in sorted(labels_dir.glob("*.json"))]
    if not fixtures or len({fixture.patient_id for fixture in fixtures}) != len(fixtures):
        raise ValueError("Expected at least one uniquely identified fixture")
    for fixture in fixtures:
        if fixture.fields.keys() != targets.keys():
            raise ValueError(f"{fixture.patient_id} must label every target field exactly once")
    rows = {}
    for fixture in fixtures:
        export = (fixtures_dir / fixture.exports["chatgpt"]).resolve()
        if not export.is_relative_to(fixtures_dir.resolve()):
            raise ValueError("Export path must be inside the fixture directory")
        before = budget.spent_usd if budget else Decimal(0)
        repository = MemoryDatabase()
        app = create_app(
            test_repository=repository, settings=settings, budget=budget, replay=replay, record=record,
            research_replay=research_replay, screened_at=fixture.last_message_at,
        )
        answers = []
        questions_asked = rounds = 0
        questions_to_completion = None
        intake = None
        error = None
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post(INTAKE_PATH, content=export.read_bytes(), headers={
                "content-type": "application/octet-stream",
            })
            if response.is_success:
                review = Review.model_validate(response.json())
                endpoint = f"{INTAKE_PATH}/{review.session_id}"
                token = response.cookies["uptake_owner"]
                selection = [chat.chat_id for chat in review.conversations if chat.relevant]
                response = await client.post(f"{endpoint}/state", json={"chat_ids": selection})
                while response.is_success:
                    state = PatientState.model_validate(response.json())
                    intake = InteractiveIntake.model_validate(
                        repository.intake_data(owner_key(token), review.session_id, "intake")
                    )
                    covered = covered_fields(fixture, intake, answers)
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
                            intake.batches[-1], fixture.fields, settings=settings, budget=budget,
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

        covered = covered_fields(fixture, intake, answers)
        row = {
            "fields": {field_id: field_id in covered for field_id in targets},
            "covered_fields": len(covered),
            "target_fields": len(targets),
            "coverage": len(covered) / len(targets),
            "supported_answers": sum(answer.field_id is not None for answer in answers),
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
