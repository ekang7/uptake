"""[D] Completeness check: which intake target fields are missing, vague or contradictory (SPEC §3[D])."""
from app.intake_form import target_field_ids
from app.llm import complete
from app.models import (
    Answer, ClinicalFact, CompletenessIn, CompletenessOut, Evidence, Gap, Model,
)

# Supplied by the patient profile, so never a gap and never asked.
# shortcut: listed here until the intake form marks profile fields itself.
PROFILE_FIELDS = frozenset(
    f"patient_information.patient_details.{leaf}" for leaf in ("name", "dob", "age_sex")
)


class FieldContent(Model):
    field_id: str
    facts: list[ClinicalFact]
    answers: list[Answer]


class VaguenessIn(Model):
    fields: list[FieldContent]


class VaguenessOut(Model):
    vague_field_ids: list[str]


def run_completeness(input: CompletenessIn) -> CompletenessOut:
    contradictory = {f for c in input.contradictions for f in c.field_ids}
    current = [f for f in input.facts if f.superseded_by is None]

    gaps: dict[str, Gap | None] = {}  # form order
    covered: list[FieldContent] = []
    for field_id in target_field_ids():
        if field_id in PROFILE_FIELDS:
            continue
        facts = [f for f in current if field_id in f.field_ids]
        answers = [a for a in input.answers if field_id in a.field_ids]
        if any(a.terminal for a in answers):
            continue
        evidence: list[Evidence] = [e for f in facts for e in f.evidence]
        if field_id in contradictory:
            gaps[field_id] = Gap(field_id=field_id, reason="contradictory", current_evidence=evidence)
        elif not facts and not answers:
            gaps[field_id] = Gap(field_id=field_id, reason="missing")
        else:
            gaps[field_id] = None
            covered.append(FieldContent(field_id=field_id, facts=facts, answers=answers))

    if covered:
        vague = set(complete("completeness", VaguenessIn(fields=covered), VaguenessOut).vague_field_ids)
        for c in covered:  # ids the model invents are ignored
            if c.field_id in vague:
                evidence = [e for f in c.facts for e in f.evidence]
                gaps[c.field_id] = Gap(field_id=c.field_id, reason="vague", current_evidence=evidence)

    return CompletenessOut(gaps=[g for g in gaps.values() if g])
