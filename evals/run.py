"""Scorecard runner: `python -m evals.run [--smoke]`."""

import argparse
import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from evals.metrics_gaps import gap_metrics
from evals.metrics_extraction import metric as extraction_metric
from evals.metrics_questions import question_metrics

ROOT = Path(__file__).resolve().parents[1]
# Each metric takes the patient fixture directories and returns {name: score}.
METRICS: list[Callable[[list[Path]], dict]] = [gap_metrics, question_metrics, extraction_metric]


def main(argv: list[str] | None = None) -> Path:
    parser = argparse.ArgumentParser()
    parser.add_argument("--smoke", action="store_true", help="first 2 patients only")
    smoke = parser.parse_args(argv).smoke

    patients = sorted(p for p in (ROOT / "fixtures" / "patients").glob("*") if p.is_dir())
    if smoke:
        patients = patients[:2]
    scores = {}
    for metric in METRICS:
        scores.update(metric(patients))

    now = datetime.now(UTC)
    card = {"at": now.isoformat(), "smoke": smoke, "patients": [p.name for p in patients], "scores": scores}
    path = ROOT / "evals" / "results" / f"{now:%Y%m%dT%H%M%S%fZ}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(card, indent=2) + "\n")
    print(json.dumps(card, indent=2))
    return path


if __name__ == "__main__":
    main()
