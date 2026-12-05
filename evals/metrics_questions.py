"""Question generator metrics (SPEC §3[E]): pre-filter validity and gaps covered per batch."""
import json
from pathlib import Path

from app.agents.completeness import PROFILE_FIELDS
from app.models import ClinicalFact, Evidence, GroundTruth, QuestionGenIn


def question_input(patient: Path) -> QuestionGenIn:
    """The labelled facts and expected gaps stand in for the upstream agents."""
    from app.ingest import chatgpt, claude

    truth = GroundTruth.model_validate_json((patient / "labels.json").read_text())
    messages = [
        m
        for parser in (chatgpt, claude)
        for m in parser.parse((patient / parser.__name__.rsplit(".", 1)[-1] / "conversations.json").read_bytes())
        if m.chat_id not in truth.non_health_chat_ids
    ]
    facts = [
        ClinicalFact(
            id=f"f{i}", category=f.category, name=f.name, negated=f.negated, subject=f.subject,
            asserted_by=f.asserted_by, certainty="unsure", field_ids=f.field_ids,
            evidence=[Evidence(chat_id=f.chat_id, message_id=f.message_id, quote=f.quote)],
        )
        for i, f in enumerate(truth.facts)
    ]
    complaint = next(
        (f.name for f in facts if "chief_complaint.primary_dermatology_concern" in f.field_ids
         and f.subject == "self" and f.asserted_by == "patient"),
        "",
    )
    gaps = [
        {"field_id": g.field_id, "reason": g.reason}
        for g in truth.expected_gaps if g.field_id not in PROFILE_FIELDS
    ]
    return QuestionGenIn(gaps=gaps, facts=facts, chief_complaint=complaint, messages=messages)


def question_metrics(patients: list[Path]) -> dict:
    from app.agents.question_gen import generate

    passed = proposed = 0
    covered, history, enriching = [], [], []
    for patient in patients:
        input = question_input(patient)
        demographics = json.loads((patient / "record.json").read_text())["demographics"]
        # Name and dob only: banning words like "white" would reject ordinary dermatology queries.
        out, ok, total = generate(input, [demographics["name"], demographics["dob"]])
        passed, proposed = passed + ok, proposed + total
        gaps = {g.field_id for g in input.gaps}
        covered.append(len({f for q in out.questions for f in q.target_field_ids} & gaps))
        history.append(sum(q.kind == "history_update" for q in out.questions))
        enriching.append(sum(q.kind == "context_enriching" for q in out.questions))
        print(f"{patient.name}: {ok}/{total} valid, {len(out.questions)} asked, "
              f"{covered[-1]} gaps, {history[-1]} history_update, {enriching[-1]} context_enriching")
    if not patients:
        return {}
    return {
        "question_prefilter_validity": passed / proposed if proposed else 0.0,
        "question_gaps_per_batch": sum(covered) / len(covered),
        "question_min_history_update": min(history),
        "question_min_context_enriching": min(enriching),
    }
