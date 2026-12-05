"""Write a scorecard containing only metrics that were measured."""

import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def write_scorecard(
    metrics: Mapping[str, Callable[[], float | int]],
    directory: Path = ROOT / "evals" / "results",
) -> Path:
    started = datetime.now(UTC)
    scorecard = {
        "timestamp": started.isoformat(),
        "metrics": {name: measure() for name, measure in metrics.items()},
    }
    report = json.dumps(scorecard, indent=2, sort_keys=True, allow_nan=False) + "\n"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{started:%Y%m%dT%H%M%S.%fZ}.json"
    with path.open("x", encoding="utf-8") as output:
        output.write(report)
    print(report, end="")
    return path


if __name__ == "__main__":
    write_scorecard({})
