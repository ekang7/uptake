"""Render the intake without a network service or browser."""

from collections.abc import Iterator
from textwrap import wrap

from app.models import CitedStatement, FactEvidence
from app.outputs import IntakeOutput


def render_json(output: IntakeOutput) -> bytes:
    return output.model_dump_json(indent=2).encode("utf-8")


def _label(field_id: str) -> str:
    return field_id.rsplit(".", 1)[-1].replace("_", " ").capitalize()


def _source(item: FactEvidence) -> str:
    return f'    Chat {item.chat_id}, message {item.message_id} | “{item.quote}”'


def _lines(output: IntakeOutput) -> Iterator[str]:
    summary = output.summary
    evidence = {fact.id: fact.evidence for fact in output.facts}

    def statement(item: CitedStatement) -> Iterator[str]:
        yield item.text
        for fact_id in item.fact_ids:
            yield from map(_source, evidence[fact_id])

    yield "Pre-visit summary"
    section = None
    for field in summary.fields:
        current = field.field_id.split(".")[0]
        if current != section:
            section = current
            yield ""
            yield _label(section)
        yield f"  {_label(field.field_id)}"
        if field.content is None:
            yield "    ________________________________________"
        else:
            for item in field.content:
                yield from statement(item)
    if summary.ambiguous_evidence_fact_count:
        yield f"Facts omitted due to ambiguous sources: {summary.ambiguous_evidence_fact_count}"
    for title, entries in (
        ("Open gaps", summary.open_gaps),
        ("Red flags", summary.red_flags),
        ("Differing reports", summary.contradictions),
        ("Conversations used", summary.provenance),
        ("Symptom timeline", output.timeline),
    ):
        if not entries:
            continue
        yield ""
        yield title
        if title == "Open gaps":
            for gap in summary.open_gaps:
                yield f"{_label(gap.field_id)} ({gap.reason})"
                yield from map(_source, gap.current_evidence)
        elif title == "Red flags":
            for flag in summary.red_flags:
                yield f"{_label(flag.category)} ({flag.status})"
                yield _source(flag.evidence) if flag.evidence else "    Source could not be verified"
        elif title == "Differing reports":
            for item in summary.contradictions:
                yield from statement(item)
        elif title == "Conversations used":
            for chat in summary.provenance:
                first = chat.first_message_at.date() if chat.first_message_at else "Unknown start"
                last = chat.last_message_at.date() if chat.last_message_at else "Unknown end"
                yield f"{chat.chat_id} | {first} to {last}"
        else:
            for row in output.timeline:
                severity = f" | {row.severity:g}/10" if row.severity is not None else ""
                date = f"{row.date} (reported)" if row.date_kind == "reported" else str(row.date)
                yield f"{date} | {row.symptom} | {_label(row.attribute)} | {row.value}{severity}"
                yield _source(row.source)


def render_pdf(output: IntakeOutput) -> bytes:
    # shortcut: the built-in PDF font uses WinAnsi; embed Unicode fonts when PDF
    # needs full script coverage. JSON preserves all source characters.
    lines = [
        line
        for paragraph in _lines(output)
        for source_line in paragraph.splitlines() or [""]
        for line in wrap(source_line, width=88) or [""]
    ]
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier /Encoding /WinAnsiEncoding >>",
    ]
    pages = []
    for start in range(0, len(lines), 54):
        page_id = len(objects) + 1
        pages.append(f"{page_id} 0 R")
        objects.append((
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {page_id + 1} 0 R >>"
        ).encode())
        stream = bytearray(b"BT /F1 10 Tf 13 TL 42 750 Td\n")
        for line in lines[start:start + 54]:
            encoded = line.encode("cp1252", errors="replace")
            escaped = encoded.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")
            stream.extend(b"(" + escaped + b") Tj T*\n")
        stream.extend(b"ET\n")
        objects.append(f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"endstream")
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(pages)}] /Count {len(pages)} >>".encode()

    document = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for index, obj in enumerate(objects, start=1):
        offsets.append(len(document))
        document.extend(f"{index} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(document)
    document.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        document.extend(f"{offset:010d} 00000 n \n".encode())
    document.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(document)
