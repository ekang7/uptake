"""PDF and JSON export of the pre-visit summary (SPEC §3[G])."""
import json
from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Table

from app.intake_form import load_intake_form
from app.models import ClinicalFact, Summary, SummaryResponse, TimelineResponse, TimelineRow

BLANK = "________________"


def export_json(
    session_id: str, summary: Summary, facts: list[ClinicalFact], timeline: list[TimelineRow]
) -> str:
    out = SummaryResponse(session_id=session_id, summary=summary, facts=facts).model_dump(mode="json")
    out["timeline"] = TimelineResponse(session_id=session_id, rows=timeline).model_dump(mode="json")["rows"]
    return json.dumps(out, indent=2)


def _title(key: str) -> str:
    return key.replace("_", " ").capitalize()


def export_pdf(summary: Summary, facts: list[ClinicalFact], timeline: list[TimelineRow]) -> bytes:
    # shortcut: built-in Helvetica only covers Latin-1; register a TTF font when non-Latin text must render.
    styles = getSampleStyleSheet()
    story = []

    def add(text: str, style: str = "BodyText"):
        story.append(Paragraph(escape(text), styles[style]))  # transcript text is not markup

    content = {f.field_id: f.sentences for f in summary.subjective + summary.patient_notes}

    def field(field_id: str):
        label = _title(field_id.rsplit(".", 1)[-1])
        sentences = content.get(field_id)
        if not sentences:
            return add(f"{label}: {BLANK}")
        add(f"{label}:")
        for s in sentences:
            add(f"{s.text} [{', '.join(s.fact_ids)}]")

    def section(node: dict, prefix: str, level: int):
        for key, child in node.items():
            if isinstance(child, dict):
                add(_title(key), f"Heading{min(level, 4)}")
                section(child, f"{prefix}{key}.", level + 1)
            else:
                field(prefix + key)

    sections = dict(load_intake_form().sections)
    notes = sections.pop("patient_notes")
    add("Pre-visit summary", "Title")
    section(sections, "", 2)

    add("Patient notes (outside the SOAP note)", "Heading1")
    section(notes, "patient_notes.", 2)

    for heading, lines in (
        ("Red flags", [
            f"{r.flag_class}: {r.matched_rule or 'classifier'} (message {r.message_id})"
            for r in summary.red_flags
        ]),
        ("Contradictions", [f"{c.description} [{', '.join(c.fact_ids)}]" for c in summary.contradictions]),
        ("Open gaps", [f"{g.field_id}: {g.reason}" for g in summary.open_gaps]),
    ):
        add(heading, "Heading2")
        for line in lines or ["None recorded"]:
            add(line)

    add("Symptom timeline", "Heading2")
    if timeline:
        cells = [["Date", "Symptom", "Attribute", "Value", "Severity", "Source message"]] + [
            [str(r.date or "undated"), r.symptom, r.attribute, r.value,
             "" if r.severity is None else str(r.severity), r.message_id]
            for r in timeline
        ]
        story.append(Table(
            [[Paragraph(escape(c), styles["BodyText"]) for c in row] for row in cells],
            colWidths=[62, 100, 70, 90, 48, 98], repeatRows=1, splitInRow=1, style=[("GRID", (0, 0), (-1, -1), 0.5, colors.grey), ("VALIGN", (0, 0), (-1, -1), "TOP")],
        ))

    add("Data provenance", "Heading2")
    p = summary.provenance
    if p.date_from and p.date_to:
        add(f"{p.date_from.date()} to {p.date_to.date()}")
    for chat in p.chats:
        add(f"{chat.source}: {chat.chat_title} ({chat.chat_id})")
    cited = {i for f in content.values() for s in f for i in s.fact_ids}
    cited |= {i for c in summary.contradictions for i in c.fact_ids}
    for f in facts:
        if f.id in cited:
            for e in f.evidence:
                add(f'[{f.id}] "{e.quote}" (message {e.message_id})')

    out = BytesIO()
    SimpleDocTemplate(out, title="Pre-visit summary").build(story)
    return out.getvalue()
