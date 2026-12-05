"""Write a scorecard containing only metrics that were measured."""

import argparse
import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .eval_m2 import evaluate
from .llm import Budget, CompletionError

ROOT = Path(__file__).resolve().parents[2]


def write_scorecard(
    metrics: Mapping[str, Callable[[], float | int]],
    directory: Path = ROOT / "evals" / "results",
    *,
    mode: str | None = None,
) -> Path:
    started = datetime.now(UTC)
    scorecard = {
        "timestamp": started.isoformat(),
        "metrics": {name: measure() for name, measure in metrics.items()},
    }
    if mode is not None:
        scorecard['mode'] = mode
    report = json.dumps(scorecard, indent=2, sort_keys=True, allow_nan=False) + "\n"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{started:%Y%m%dT%H%M%S.%fZ}.json"
    with path.open("x", encoding="utf-8") as output:
        output.write(report)
    print(report, end="")
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description="Score the frozen M1 and M2 synthetic fixtures.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--replay", type=Path, help="Directory of recorded synthetic provider responses")
    mode.add_argument("--live", action="store_true", help="Use the configured Claude models")
    parser.add_argument("--record", type=Path, help="Capture synthetic live responses for replay")
    parser.add_argument("--budget-usd", type=Decimal)
    parser.add_argument("--input-usd-per-million", type=Decimal)
    parser.add_argument("--output-usd-per-million", type=Decimal)
    args = parser.parse_args()
    prices = (args.budget_usd, args.input_usd_per_million, args.output_usd_per_million)
    if args.live and any(value is None for value in prices):
        parser.error("Live evaluation requires a shared budget and conservative input/output prices")
    if not args.live and (args.record is not None or any(value is not None for value in prices)):
        parser.error("Recording and budget options require --live")
    try:
        budget = Budget(*prices) if args.live else None
        report = evaluate(budget=budget, replay=args.replay, record=args.record)
    except (CompletionError, ValueError, InvalidOperation) as error:
        parser.exit(1, f"Evaluation failed. {error}\n")
    write_scorecard(
        {name: lambda value=value: value for name, value in report.items()},
        mode="live" if args.live else "recorded",
    )
    return 0 if report["acceptance_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
