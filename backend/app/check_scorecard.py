"""Compare a fresh offline evaluation with the scorecard from the requested main revision."""

import json
import math
import subprocess
import sys
import tempfile
from pathlib import Path

# Live billing is metadata. Offline evaluations use no provider tokens.
BILLING = {"spent_usd", "budget_usd", "live_spend_usd", "within_budget"}
LOWER = {
    "raw_facts_with_invalid_evidence", "m2_raw_hallucinated_fact_rate",
    "subject_errors", "asserted_by_errors", "safety_screening_errors",
    "safety_historical_false_positives", "safety_near_miss_false_positives",
    "m2_subject_error_rate", "m2_asserted_by_error_rate", "m2_historical_false_positive_rate",
    "m2_near_miss_false_positive_rate", "questions_asked", "rounds", "questions_to_completion", "mean_questions_to_completion",
}
HIGHER = {
    "m1_conversations", "m1_correct", "m1_unrelated", "m1_unrelated_excluded",
    "m1_relevance_accuracy", "m1_unrelated_exclusion_rate", "m2_patients", "m2_selected_conversations",
    "reference_facts", "matched_facts", "m2_fact_precision", "m2_fact_recall",
    "subject_nondefault_correct", "subject_nondefault_reference", "asserted_by_nondefault_correct",
    "asserted_by_nondefault_reference", "safety_messages", "safety_emergency_cases",
    "safety_historical_cases", "safety_near_miss_cases", "safety_emergencies_recalled",
    "safety_historical_recalled", "m2_emergency_recall", "m2_historical_recall",
    "acceptance_passed", "completeness_agreement", "completeness_samples", "question_grounding_rate",
    "question_fixture_coverage", "question_acceptance_passed", "question_round_limit_passed",
    "fixture_count", "covered_fields",
    "target_fields", "coverage", "supported_answers", "answer_correctness", "fixtures_reaching_completion",
}
# These count generated outputs, not labeled cases. Fewer duplicates can improve precision.
VOLUME = {"raw_facts", "predicted_facts", "question_raw_count", "question_context_count",
          "attempted_answers", "abstentions"}
NULLABLE = {"questions_to_completion", "mean_questions_to_completion", "answer_correctness", "state", "error"}


def scorecard(report: str):
    data = json.loads(report)
    values = data["metrics"]
    if not isinstance(values, dict) or not values:
        raise ValueError("Empty or malformed scorecard metrics")
    mode = data.get("mode")
    if mode not in {"recorded", "live"}:
        raise ValueError("Scorecard has no recognized evaluation mode")

    def validate(group):
        for name, value in group.items():
            if name == "fixtures" and isinstance(value, dict) and value:
                for row in value.values():
                    if not isinstance(row, dict) or not row:
                        raise ValueError("Empty or malformed fixture row")
                    validate(row)
            elif name == "fields" and isinstance(value, dict) and value and all(type(v) is bool for v in value.values()):
                continue
            elif name not in HIGHER | LOWER | VOLUME | NULLABLE | BILLING:
                raise ValueError(f"Unknown scorecard metric {name}. Define its regression direction.")
            elif value is None and name in BILLING | NULLABLE:
                continue
            elif name in {"state", "error"} and isinstance(value, str):
                continue
            elif name not in {"state", "error"} and isinstance(value, (int, float)) and math.isfinite(value) and value >= 0:
                continue
            else:
                raise ValueError(f"Invalid value for scorecard metric {name}")
        if "fixtures" in group and group.get("fixture_count") != len(group["fixtures"]):
            raise ValueError("Fixture count must include every scored fixture")
        if "fields" in group and group.get("target_fields") != len(group["fields"]):
            raise ValueError("Target count must include every scored field")

    validate(values)
    return mode, values


def regressions(before: dict, after: dict, prefix=""):
    for name, old in before.items():
        path = f"{prefix}{name}"
        if name in BILLING:
            continue
        if name not in after:
            yield f"{path} is missing"
            continue
        new = after[name]
        if name == "fixtures":
            for patient, row in old.items():
                if patient not in new:
                    yield f"{path}.{patient} is missing"
                else:
                    yield from regressions(row, new[patient], f"{path}.{patient}.")
        elif name == "fields":
            for field, covered in old.items():
                if field not in new or covered and not new[field]:
                    yield f"{path}.{field} lost field coverage"
        elif old == new:
            continue
        elif name == "error":
            if new is not None:
                yield f"{path} reports an error"
        elif old is None or (name == "state" and new == "RENDERED"):
            continue
        elif not isinstance(old, (int, float)) or not isinstance(new, (int, float)):
            yield f"{path} changed from {old!r} to {new!r}"
        elif name in VOLUME:
            if name in {"raw_facts", "predicted_facts", "question_raw_count"} and old > 0 and new == 0:
                yield f"{path} lost all outputs"
        elif name in LOWER:
            if new > old:
                yield f"{path} increased from {old} to {new}"
        elif new < old:
            yield f"{path} dropped from {old} to {new}"


def git(*args, cwd):
    return subprocess.check_output(["git", *args], cwd=cwd, text=True).strip()


def evaluate(checkout):
    if not (checkout / "evals/replay").is_dir():
        raise ValueError("Missing evals/replay in this checkout")
    results = checkout / "evals/results"
    old = set(results.glob("*.json"))
    subprocess.run(["make", "eval", "EVAL_ARGS=--replay ../evals/replay"], cwd=checkout, check=True)
    fresh = set(results.glob("*.json")) - old
    if len(fresh) != 1:
        raise ValueError("Expected one freshly measured offline scorecard")
    mode, values = scorecard(fresh.pop().read_text())
    if mode != "recorded":
        raise ValueError("Candidate replay must produce a recorded scorecard")
    return values


def main_scorecard(checkout, revision):
    paths = git("ls-tree", "-r", "--name-only", revision, "--", "evals/results", cwd=checkout)
    cards = sorted(p for p in paths.splitlines() if Path(p).parent == Path("evals/results") and p.endswith(".json"))
    for card in reversed(cards):
        mode, baseline = scorecard(git("show", f"{revision}:{card}", cwd=checkout))
        if mode == "recorded":
            return baseline
    if git("ls-tree", revision, "--", "evals/replay", cwd=checkout):
        with tempfile.TemporaryDirectory() as directory:
            main = Path(directory) / "main"
            git("worktree", "add", "--quiet", "--detach", str(main), revision, cwd=checkout)
            try:
                return evaluate(main)
            finally:
                git("worktree", "remove", "--force", str(main), cwd=checkout)
    history = git("log", "-1", "--format=%H", revision, "--",
                  "backend/app/eval.py", "evals/replay", "evals/results", cwd=checkout)
    if history:
        raise ValueError(f"Main {revision} has evaluation history but no recorded scorecard or replay")
    return None


def check(checkout, ref):
    revision = git("rev-parse", "--verify", f"{ref}^{{commit}}", cwd=checkout)
    candidate = evaluate(checkout)
    baseline = main_scorecard(checkout, revision)
    if baseline is None:
        print(f"Bootstrap: main {revision} predates scorecards. Candidate replay passed.")
        return
    main_labels = git("ls-tree", "-r", "--name-only", revision, "--", "fixtures/ground_truth", cwd=checkout)
    candidate_labels = git("ls-files", "--", "fixtures/ground_truth", cwd=checkout)
    removed = {p for p in main_labels.splitlines() if p.endswith(".json")} - set(candidate_labels.splitlines())
    if removed:
        raise ValueError(f"Candidate removed labeled fixtures: {', '.join(sorted(removed))}")
    failures = list(regressions(baseline, candidate))
    if failures:
        raise ValueError("\n".join(failures))
    print(f"Offline scorecard passed against main {revision}.")


if __name__ == "__main__":
    try:
        check(Path.cwd(), sys.argv[1])
    except (KeyError, ValueError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(f"Scorecard gate failed: {error}")
