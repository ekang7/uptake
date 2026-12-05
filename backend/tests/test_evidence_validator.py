import pytest

from app.models import SourceMessage
from app.validators.evidence import validate_facts


def msg(id="m1", source="chatgpt", chat="c1", text="I have a red rash."):
    return SourceMessage(id=id, source=source, chat_id=chat, chat_title="chat", role="user", timestamp=None, text=text)


def fact(evidence=None, *, asserted_by="patient"):
    return {"id": "f1", "category": "symptom", "name": "rash", "attributes": {}, "negated": False,
            "subject": "self", "asserted_by": asserted_by, "certainty": "confirmed", "reported_at": "2026-01-01T00:00:00Z",
            "evidence": evidence if evidence is not None else [{"chat_id": "c1", "message_id": "m1", "quote": "red rash"}]}


@pytest.mark.parametrize("asserted_by", ["patient", "ai_suggestion"])
def test_accepts_exact_quote_and_preserves_attribution(asserted_by):
    accepted, rejected = validate_facts([fact(asserted_by=asserted_by)], [msg(), msg(source="claude", chat="c2")])
    assert not rejected
    assert [item.asserted_by for item in accepted] == [asserted_by]
    assert accepted[0].evidence[0].quote == "red rash"


@pytest.mark.parametrize("evidence", [
    pytest.param([], id="missing-evidence"),
    pytest.param([{"chat_id": "other", "message_id": "m1", "quote": "red rash"}], id="wrong-chat"),
    pytest.param([{"chat_id": "c1", "message_id": "missing", "quote": "red rash"}], id="unknown-message"),
    pytest.param([{"chat_id": "c1", "message_id": "m1", "quote": ""}], id="empty-quote"),
    pytest.param([{"chat_id": "c1", "message_id": "m1", "quote": "   "}], id="whitespace-quote"),
    pytest.param([{"chat_id": "c1", "message_id": "m1", "quote": "rash red"}], id="changed-quote"),
])
def test_rejects_bad_citation_and_preserves_raw_record(evidence):
    bad = fact(evidence)
    accepted, rejected = validate_facts([bad], [msg()])
    assert not accepted
    assert rejected[0] is bad


def test_rejects_ambiguous_message_identity_across_providers():
    record = fact()
    messages = [msg(), msg(source="claude", text="different")]
    assert validate_facts([record], messages) == ([], [record])
