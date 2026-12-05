from app.models import Attributes, ClinicalFact, Evidence
from app.timeline import build_timeline


def fact(id, **kw):
    base = dict(
        id=id, category="symptom", name="itch", negated=False, subject="self", asserted_by="patient",
        certainty="confirmed", evidence=[Evidence(chat_id="c", message_id=id, quote="q")],
    )
    return ClinicalFact(**base | kw)


def test_same_message_id_in_two_chats_keeps_both():
    rows = build_timeline([
        fact("a", evidence=[Evidence(chat_id=c, message_id="m", quote="q")]) for c in ("c1", "c2")
    ])
    assert [r.chat_id for r in rows] == ["c1", "c2"]


def test_rows():
    rows = build_timeline([
        fact("undated"),
        fact("mar", reported_at="2026-03-02T10:00:00", attributes=Attributes(severity_0_10=7)),
        fact("jan", observed_at="2026-01-05", superseded_by="mar",
             attributes=Attributes(severity_0_10=4, location="elbows")),
        fact("no", negated=True, observed_at="2026-02-01"),
        fact("mum", subject="family:mother"),
        fact("ai", asserted_by="ai_suggestion"),
        fact("med", category="medication"),
    ])
    assert [(r.message_id, r.attribute, r.value, r.severity) for r in rows] == [
        ("jan", "location", "elbows", 4),
        ("no", "presence", "absent", None),
        ("mar", "severity", "7", 7),
        ("undated", "presence", "present", None),
    ]
