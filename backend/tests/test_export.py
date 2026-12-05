import json

from app.export import export_json, export_pdf
from app.models import CitedSentence, Provenance, Summary, SummaryField
from app.timeline import build_timeline
from test_summarizer import label_facts


def test_exports():
    facts = label_facts("p01")
    summary = Summary(
        subjective=[SummaryField(
            field_id="chief_complaint.primary_dermatology_concern",
            # Transcript text must not be read as reportlab markup.
            sentences=[CitedSentence(text="<b>itch & <rash", fact_ids=[facts[0].id])],
        )],
        patient_notes=[], open_gaps=[], contradictions=[], red_flags=[],
        provenance=Provenance(chats=[]),
    )
    rows = build_timeline(facts)
    data = json.loads(export_json("s1", summary, facts, rows))
    assert data["summary"] == summary.model_dump(mode="json")
    assert len(data["timeline"]) == len(rows) > 0
    assert export_pdf(summary, facts, rows).startswith(b"%PDF")
    tall = rows[0].model_copy(update={"value": "long value " * 600})  # taller than a page
    assert export_pdf(summary, facts, [tall]).startswith(b"%PDF")
