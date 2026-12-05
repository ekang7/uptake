"""Score predicted Gap arrays against frozen B1 patient field labels."""

import argparse
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Literal, Self

from pydantic import TypeAdapter, model_validator

from .eval import ROOT, write_scorecard
from .models import Contract, FieldId, Gap, GapReason


class FieldLabel(Contract):
    expected: Literal["known", "gap"]
    reason: GapReason | None

    @model_validator(mode="after")
    def validate_reason(self) -> Self:
        if (self.expected == "gap") != (self.reason is not None):
            raise ValueError("Gap labels must have a reason and known labels must have none")
        return self


def score_completeness(
    predictions: Mapping[str, Sequence[Gap]],
    labels_dir: Path = ROOT / "fixtures" / "ground_truth",
) -> dict[str, float | int]:
    paths = {path.stem: path for path in labels_dir.glob("*.json")}
    if not paths or paths.keys() != predictions.keys():
        raise ValueError("Predictions must cover every labeled patient exactly once")
    labels_type = TypeAdapter(dict[FieldId, FieldLabel])
    correct = samples = 0
    for patient_id, path in paths.items():
        document = json.loads(path.read_text(encoding="utf-8"))
        labels = labels_type.validate_python({
            field_id: {key: label[key] for key in ("expected", "reason")}
            for field_id, label in document["fields"].items()
        })
        gaps = {gap.field_id: gap.reason for gap in predictions[patient_id]}
        if len(gaps) != len(predictions[patient_id]):
            raise ValueError("Duplicate predicted field ID")
        correct += sum(gaps.get(field_id) == label.reason for field_id, label in labels.items())
        samples += len(labels.keys() | gaps.keys())
    if not samples:
        raise ValueError("No completeness fields to score")
    return {"completeness_agreement": correct / samples, "completeness_samples": samples}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("predictions", type=Path, help="JSON object of patient IDs to Gap arrays")
    args = parser.parse_args()
    predictions = TypeAdapter(dict[str, list[Gap]]).validate_json(args.predictions.read_bytes())
    metrics = score_completeness(predictions)
    write_scorecard({name: (lambda value=value: value) for name, value in metrics.items()})
    raise SystemExit(metrics["completeness_agreement"] < 0.9)
