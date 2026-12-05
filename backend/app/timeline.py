"""Symptom timeline (SPEC §3[G]): deterministic rows from facts."""
from datetime import date

from app.models import ClinicalFact, TimelineRow


def build_timeline(facts: list[ClinicalFact]) -> list[TimelineRow]:
    """The patient's own symptoms, oldest first, undated last. Superseded facts stay: they are history."""
    rows: dict[tuple, TimelineRow] = {}
    for f in facts:
        if f.category != "symptom" or f.subject != "self" or f.asserted_by == "ai_suggestion":
            continue
        values = f.attributes.model_dump(exclude_none=True)
        severity = values.pop("severity_0_10", None)
        if f.negated:
            values, severity = {"presence": "absent"}, None
        elif not values:
            values = {"presence": "present"} if severity is None else {"severity": severity}
        when = f.observed_at or (f.reported_at.date() if f.reported_at else None)
        source = f.evidence[0]
        for attribute, value in values.items():
            row = TimelineRow(
                date=when, symptom=f.name, attribute=attribute, value=str(value), severity=severity,
                chat_id=source.chat_id, message_id=source.message_id, fact_id=f.id,
            )
            # A merged or superseding fact can repeat a row.
            rows.setdefault((when, f.name, attribute, row.value, severity, source.chat_id, source.message_id), row)
    return sorted(rows.values(), key=lambda r: (r.date is None, r.date or date.min))
