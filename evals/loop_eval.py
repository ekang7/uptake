"""Full intake loop with the simulated patient (SPEC §5), live: `python -m evals.loop_eval [--smoke]`.

completeness: target fields with a fact or substantive answer and no open gap. closed: adds opt-outs.
Substantive answers are checked against the record by run_simulated_patient, which turns any
answer without a supporting record quote into "don't know".
"""

import json
import sys
from collections import Counter
from pathlib import Path

from app.agents.simulated_patient import run_simulated_patient
from app.db import InMemoryRepo
from app.intake_form import target_field_ids
from app.models import SimulatedPatientIn, UploadRequest
from evals import run


def score(facts, answers, gaps, targets: set[str], asked: int, escalated: bool) -> dict:
    filled = {f for x in facts if x.superseded_by is None for f in x.field_ids}
    filled |= {f for a in answers if not a.terminal for f in a.field_ids}
    filled -= {g.field_id for g in gaps}  # still missing, vague or contradictory
    opted_out = {f for a in answers if a.terminal for f in a.field_ids}
    completed = not escalated and not any(
        g.field_id in targets and g.field_id not in opted_out for g in gaps
    )
    terminals = Counter(a.terminal for a in answers if a.terminal)
    return {
        "completeness": len(filled & targets) / len(targets),
        "completeness_closed": len((filled | opted_out) & targets) / len(targets),
        "questions": asked,
        "questions_to_completion": asked if completed else None,
        "completed": int(completed),
        "escalated": int(escalated),
        "answered": sum(not a.terminal for a in answers),
        **{t: terminals[t] for t in ("dont_know", "prefer_not_to_say", "not_applicable")},
    }


def run_patient(patient: Path) -> dict:
    from app import orchestrator
    from app.agents.completeness import PROFILE_FIELDS
    from app.ingest import pipeline

    parse = pipeline.parse
    messages = [
        m
        for source in ("chatgpt", "claude")
        for m in parse(source, (patient / source / "conversations.json").read_bytes(), None, None)
    ]
    repo = InMemoryRepo()
    # An upload takes one export; each patient has two, so hand create() both parsed.
    pipeline.parse = lambda *_: messages
    try:
        sid = orchestrator.create(repo, UploadRequest(source="chatgpt"), None).session_id
    finally:
        pipeline.parse = parse
    chats = orchestrator.load(repo, sid).chats
    orchestrator.select(repo, sid, [c.chat_id for c in chats if c.selected])

    record = (patient / "record.json").read_text()
    for _ in range(orchestrator.MAX_ROUNDS + 1):  # bounds spend if the loop fails to terminate
        batch = orchestrator.batch(repo, sid)
        if not batch.questions:
            break
        asked = {q.id: q for q in orchestrator.questions(repo, sid)}
        questions = [asked[q.id] for q in batch.questions]
        out = run_simulated_patient(SimulatedPatientIn(record=record, questions=questions))
        orchestrator.answer(repo, sid, out.answers)

    session = orchestrator.load(repo, sid)
    if session.state not in ("RENDERED", "ESCALATED"):
        raise RuntimeError(f"loop stopped in state {session.state}")
    return score(
        orchestrator.facts(repo, sid),
        orchestrator.answers(repo, sid),
        session.gaps,
        set(target_field_ids()) - PROFILE_FIELDS,
        len(orchestrator.questions(repo, sid)),
        session.state == "ESCALATED",
    )


def loop_metrics(patients: list[Path]) -> dict:
    """Per-patient scores and their means; a failed patient is reported and left out of the means."""
    results, metrics = [], {}
    for patient in patients:
        try:
            result = run_patient(patient)
        except Exception as e:  # keep the scores already paid for
            print(f"{patient.name} failed: {type(e).__name__}: {e}", file=sys.stderr)
            continue
        results.append(result)
        metrics |= {f"loop_{k}_{patient.name}": v for k, v in result.items()}
    metrics["loop_failed"] = len(patients) - len(results)
    for key in results[0] if results else ():
        values = [r[key] for r in results if r[key] is not None]
        # questions_to_completion averages completed patients only.
        metrics[f"loop_mean_{key}"] = sum(values) / len(values) if values else None
    return metrics


def main(argv: list[str] | None = None) -> None:
    try:
        import app.orchestrator  # noqa: F401
    except ModuleNotFoundError as e:
        if e.name != "app.orchestrator":
            raise
        sys.exit("app.orchestrator is not available yet (D1); nothing was run.")
    run.METRICS[:] = [loop_metrics]
    if json.loads(run.main(argv).read_text())["scores"]["loop_failed"]:
        sys.exit("some patients failed; the means leave them out.")


if __name__ == "__main__":
    main()
