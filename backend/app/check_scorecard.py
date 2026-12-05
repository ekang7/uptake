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
    "questions_asked", "rounds", "questions_to_completion", "mean_questions_to_completion",
}
# These count generated outputs, not labeled cases. Fewer duplicates can improve precision.
VOLUME = {"raw_facts", "predicted_facts", "question_raw_count", "question_context_count",
          "attempted_answers", "abstentions"}
NULLABLE = {"questions_to_completion", "mean_questions_to_completion", "answer_correctness", "state", "error"}


def metrics(report: str) -> dict:
    values = json.loads(report)["metrics"]
    if not isinstance(values, dict) or not values:
        raise ValueError("Empty or malformed scorecard metrics")

    def validate(group):
        for name, value in group.items():
            if isinstance(value, dict) and value:
                validate(value)
            elif isinstance(value, (int, float)) and math.isfinite(value) and value >= 0:
                continue
            elif value is None and name in BILLING | NULLABLE:
                continue
            elif isinstance(value, str) and name in {"state", "error"}:
                continue
            else:
                raise ValueError(f"Invalid value for scorecard metric {name}")

    validate(values)
    return values


def regressions(before: dict, after: dict, prefix=""):
    for name, old in before.items():
        path = f"{prefix}{name}"
        if name in BILLING:
            continue
        if name not in after:
            yield f"{path} is missing"
            continue
        new = after[name]
        if isinstance(old, dict) and isinstance(new, dict):
            yield from regressions(old, new, path + ".")
        elif old == new:
            continue
        elif name == "error":
            if new is not None:
                yield f"{path} reports an error"
        elif old is None:
            continue
        elif not isinstance(old, (int, float)) or not isinstance(new, (int, float)):
            yield f"{path} changed from {old!r} to {new!r}"
        elif name in VOLUME:
            if name in {"raw_facts", "predicted_facts", "question_raw_count"} and old > 0 and new == 0:
                yield f"{path} lost all outputs"
        elif name in LOWER or name.endswith(("_errors", "_error_rate", "_false_positives", "_false_positive_rate")):
            if new > old:
                yield f"{path} increased from {old} to {new}"
        elif new < old:
            yield f"{path} dropped from {old} to {new}"


def git(*args, cwd):
    return subprocess.check_output(["git", *args], cwd=cwd, text=True).strip()


def evaluate(checkout):
    results = checkout / "evals/results"
    old = set(results.glob("*.json"))
    subprocess.run(["make", "eval", "EVAL_ARGS=--replay ../evals/replay"], cwd=checkout, check=True)
    fresh = set(results.glob("*.json")) - old
    if len(fresh) != 1:
        raise ValueError("Expected one freshly measured offline scorecard")
    return metrics(fresh.pop().read_text())


def check(checkout, ref):
    revision = git("rev-parse", "--verify", f"{ref}^{{commit}}", cwd=checkout)
    candidate = evaluate(checkout)
    paths = git("ls-tree", "-r", "--name-only", revision, "--", "evals/results", cwd=checkout)
    cards = sorted(p for p in paths.splitlines() if Path(p).parent == Path("evals/results") and p.endswith(".json"))
    if cards:
        baseline = metrics(git("show", f"{revision}:{cards[-1]}", cwd=checkout))
    elif git("ls-tree", revision, "--", "evals/replay", cwd=checkout):
        with tempfile.TemporaryDirectory() as directory:
            main = Path(directory) / "main"
            git("worktree", "add", "--quiet", "--detach", str(main), revision, cwd=checkout)
            try:
                baseline = evaluate(main)
            finally:
                git("worktree", "remove", "--force", str(main), cwd=checkout)
    else:
        history = git("log", "-1", "--format=%H", revision, "--",
                      "backend/app/eval.py", "evals/replay", "evals/results", cwd=checkout)
        if history:
            raise ValueError(f"Main {revision} has evaluation history but no available scorecard or replay")
        print(f"Bootstrap: main {revision} predates scorecards. Candidate replay passed.")
        return
    failures = list(regressions(baseline, candidate))
    if failures:
        raise ValueError("\n".join(failures))
    print(f"Offline scorecard passed against main {revision}.")


if __name__ == "__main__":
    try:
        check(Path.cwd(), sys.argv[1])
    except (KeyError, ValueError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(f"Scorecard gate failed: {error}")
