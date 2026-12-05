"""Live red-flag scores: PYTHONPATH=backend uv run --project backend python evals/red_flags/score.py [case_id ...]"""

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.agents.safety import run_safety
from app.models import SafetyIn, SourceMessage

CASES = Path(__file__).with_name("cases.jsonl")
EXPECTED = {"escalate": "emergency", "flag": "historical", "none": "none"}


def safety_in(case: dict) -> SafetyIn:
    message = SourceMessage(
        id=case["id"], source="portal", chat_id="eval", chat_title="eval", role="user",
        timestamp=case["message_timestamp"], text=case["text"],
    )
    return SafetyIn(message=message, reference_time=f"{case['reference_date']}T23:59:59+00:00")


def _run(case: dict) -> str:
    try:
        return run_safety(safety_in(case)).flag_class
    except Exception as e:  # counted as a miss, so one failure does not waste the paid run
        return f"error: {type(e).__name__}: {e}"


def main(ids: list[str]) -> int:
    cases = [json.loads(line) for line in CASES.read_text().splitlines()]
    if unknown := set(ids) - {c["id"] for c in cases}:
        print(f"unknown case ids: {', '.join(sorted(unknown))}")
        return 2
    cases = [c for c in cases if not ids or c["id"] in ids]
    with ThreadPoolExecutor(8) as pool:
        got = list(pool.map(_run, cases))
    rows = list(zip(cases, got))
    for case, actual in rows:
        if actual != EXPECTED[case["expected"]]:
            print(f"miss {case['id']}: got {actual}")
    for cls in ("emergency", "historical", "near_miss"):
        part = [(c, a) for c, a in rows if c["class"] == cls]
        if part:
            hit = sum(a == EXPECTED[c["expected"]] for c, a in part)
            print(f"{cls} recall: {hit}/{len(part)}")
    escalated = sum(c["class"] == "historical" and a == "emergency" for c, a in rows)
    near = [a for c, a in rows if c["class"] == "near_miss" and not a.startswith("error")]
    errors = sum(a.startswith("error") for a in got)
    missed = sum(c["class"] == "emergency" and a != "emergency" for c, a in rows)
    print(f"historical escalated: {escalated}")
    print(f"near-miss false positives: {sum(a != 'none' for a in near)}/{len(near)}")
    print(f"errors: {errors}")
    return int(bool(errors or missed or escalated))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
