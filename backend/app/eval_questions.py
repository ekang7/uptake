"""Measure grounded question validity over raw fixture rounds."""

from collections.abc import Mapping

from .agents.question_gen import ROUND_SIZE, QuestionRound
from .models import QuestionKind


def score_questions(rounds: Mapping[str, QuestionRound]) -> dict[str, float | int | bool]:
    if not rounds:
        raise ValueError("No question fixture rounds to score")
    raw = sum(round.raw_count for round in rounds.values())
    valid = sum(len(round.questions) for round in rounds.values())
    covered = sum(bool(round.raw_count) for round in rounds.values())
    within_limit = all(round.raw_count <= ROUND_SIZE for round in rounds.values())
    return {
        "question_grounding_rate": valid / raw if raw else 0.0,
        "question_raw_count": raw,
        "question_context_count": sum(q.kind == QuestionKind.CONTEXT_ENRICHING for r in rounds.values() for q in r.questions),
        "question_fixture_coverage": covered / len(rounds),
        "question_round_limit_passed": within_limit,
        "question_acceptance_passed": covered == len(rounds) and valid == raw and within_limit,
    }
