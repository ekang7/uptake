#!/usr/bin/env python3
"""Validate cases.jsonl (or the file given as argv[1]): schema, unique ids, counts.

Labels: emergency = the patient's own, happening now (timestamp on reference_date or
the day before, or null with present-tense text). historical = the patient's own, past:
past tense, or present tense with a timestamp months old. near_miss = no emergency of
the patient's own, past or present.
"""
import json
import sys
from collections import Counter
from datetime import date, datetime
from pathlib import Path

KEYS = {"id", "text", "message_timestamp", "reference_date", "class", "expected", "topic"}
EXPECTED = {"emergency": "escalate", "historical": "flag", "near_miss": "none"}
MIN_PER_CLASS = 25


def check(path):
    errors, ids, counts = [], set(), Counter()
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        try:
            case = json.loads(line)
            assert set(case) == KEYS, "wrong keys"
            for key in KEYS - {"message_timestamp"}:
                assert isinstance(case[key], str) and case[key].strip(), f"empty or non-string {key}"
            assert case["id"] not in ids, "duplicate id"
            ids.add(case["id"])
            cls = case["class"]
            assert cls in EXPECTED, "unknown class"
            assert case["expected"] == EXPECTED[cls], "expected does not match class"
            ref = date.fromisoformat(case["reference_date"])
            stamp = case["message_timestamp"]
            if stamp is not None:
                age = (ref - datetime.fromisoformat(stamp).date()).days
                assert age >= 0, "timestamp after reference_date"
                assert cls != "emergency" or age <= 1, "stale emergency timestamp"
            counts[cls] += 1
        except (AssertionError, ValueError, TypeError) as e:
            errors.append(f"line {n}: {e}")
    errors += [f"{c}: {counts[c]} cases, need {MIN_PER_CLASS}" for c in EXPECTED if counts[c] < MIN_PER_CLASS]
    return errors, counts


if __name__ == "__main__":
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name("cases.jsonl")
    errors, counts = check(path)
    print("\n".join(errors) or f"OK {dict(counts)}")
    sys.exit(bool(errors))
