"""PYTHONPATH=backend uv run --project backend --locked python -m evals.loop_eval --smoke"""

import json
import sys
from collections import Counter
from pathlib import Path
from time import monotonic, sleep

from app.agents.simulated_patient import run_simulated_patient
from app.db import InMemoryRepo
from app.intake_form import target_field_ids
from app.models import SimulatedPatientIn, UploadRequest
from evals import run


def score(facts, answers, gaps, targets: set[str], asked: int) -> dict:
    # filled: a fact or substantive answer, no open gap, no opt-out. closed: filled or opted out.
    filled = {f for x in facts if x.superseded_by is None for f in x.field_ids}
    filled |= {f for a in answers if not a.terminal for f in a.field_ids}
    filled -= {g.field_id for g in gaps}  # still missing, vague or contradictory
    opted_out = {f for a in answers if a.terminal for f in a.field_ids}
    filled -= opted_out  # the checker drops an opted-out field's gap, even a vague one
    completed = targets <= filled | opted_out
    terminals = Counter(a.terminal for a in answers if a.terminal)
    return {
        "completeness": len(filled & targets) / len(targets),
        "completeness_closed": len((filled | opted_out) & targets) / len(targets),
        "questions": asked,
        "questions_to_completion": asked if completed else None,
        "completed": int(completed),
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
    max_questions = orchestrator.MAX_FORM_QUESTIONS + orchestrator.MAX_EXTRA_QUESTIONS
    sent, wait_until = 0, monotonic() + 120
    while True:
        batch = orchestrator.batch(repo, sid)
        if batch.state == "RENDERED":
            break
        if not batch.questions:
            if not batch.working or monotonic() >= wait_until:
                raise RuntimeError(f"loop stalled in state {batch.state}")
            sleep(1)
            continue
        if sent >= max_questions:
            raise RuntimeError("question budget exceeded")
        asked = {q.id: q for q in orchestrator.questions(repo, sid)}
        q = asked[batch.questions[0].id]
        out = run_simulated_patient(SimulatedPatientIn(record=record, questions=[q]))
        if len(out.answers) != 1 or out.answers[0].question_id != q.id:
            raise RuntimeError("simulated patient did not answer the current question")
        orchestrator.answer(repo, sid, out.answers)
        sent += 1
        wait_until = monotonic() + 120

    session = orchestrator.load(repo, sid)
    asked = orchestrator.questions(repo, sid)
    form = sum(q.kind == "form_filling" for q in asked)
    extra = len(asked) - form
    return score(
        orchestrator.facts(repo, sid),
        orchestrator.answers(repo, sid),
        session.gaps,
        set(target_field_ids()) - PROFILE_FIELDS,
        len(asked),
    ) | {"form_questions": form, "extra_questions": extra}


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
