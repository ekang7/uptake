import io
import json
import zipfile
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from app import ingest
from app.ingest import chatgpt, claude, paste
from app.models import paste_message_id

GOLDEN = Path(__file__).parent / "golden"
PATIENTS = Path(__file__).parents[2] / "fixtures" / "patients"


def test_chatgpt_keeps_active_branch_only():
    msgs = chatgpt.parse((GOLDEN / "chatgpt_conversations.json").read_bytes())
    assert [m.id for m in msgs] == ["cg-u1", "cg-a2"]
    assert [m.role for m in msgs] == ["user", "assistant"]
    assert msgs[0].text == "I have an itchy rash on my elbow."
    assert msgs[0].timestamp == datetime.fromtimestamp(1788256900, UTC)
    assert {m.source for m in msgs} == {"chatgpt"}
    assert msgs[0].chat_title == "Itchy elbow rash"


def test_chatgpt_accepts_zip():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.write(GOLDEN / "chatgpt_conversations.json", "conversations.json")
    assert [m.id for m in chatgpt.parse(buf.getvalue())] == ["cg-u1", "cg-a2"]


def test_chatgpt_password_zip_is_bad_input():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("conversations.json", "[]")
    data = bytearray(buf.getvalue())
    central = data.index(b"PK\x01\x02")
    data[central + 8] |= 1  # the "encrypted" flag: reading now needs a password
    with pytest.raises(ValueError):
        chatgpt.parse(bytes(data))


def test_claude_golden():
    msgs = claude.parse((GOLDEN / "claude_conversations.json").read_bytes())
    assert [(m.id, m.role) for m in msgs] == [("cl-msg-1", "user"), ("cl-msg-2", "assistant")]
    assert msgs[0].timestamp == datetime(2026, 9, 3, 14, 0, tzinfo=UTC)
    assert msgs[0].chat_id == "cl-conv-1"


def test_paste_golden():
    text = (GOLDEN / "paste.txt").read_text()
    msgs = paste.parse(text)
    assert [m.role for m in msgs] == ["user", "assistant", "user"]
    assert [m.id for m in msgs] == [paste_message_id(text, i) for i in range(3)]
    assert all(m.timestamp is None for m in msgs)
    assert paste.parse(text, date(2026, 11, 1))[0].timestamp == datetime(2026, 11, 1, tzinfo=UTC)


def test_paste_unlabelled_is_one_user_message():
    msgs = paste.parse("just a note about my knee\n")
    assert [(m.role, m.text) for m in msgs] == [("user", "just a note about my knee\n")]


def _chatgpt(mapping, current):
    return json.dumps([{"conversation_id": "c", "title": "t", "current_node": current, "mapping": mapping}]).encode()


def _node(parent, message=None):
    return {"parent": parent, "message": message}


def test_chatgpt_rejects_cycle():
    data = _chatgpt({"a": _node("b"), "b": _node("a")}, "a")
    with pytest.raises(ValueError, match="cycle"):
        chatgpt.parse(data)


def test_chatgpt_rejects_broken_parent():
    data = _chatgpt({"a": _node("gone")}, "a")
    with pytest.raises(ValueError, match="missing node"):
        chatgpt.parse(data)


def test_chatgpt_zip_member_size_limit(monkeypatch):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.write(GOLDEN / "chatgpt_conversations.json", "conversations.json")
    monkeypatch.setattr(chatgpt, "MAX_EXPORT_BYTES", 100)
    with pytest.raises(ValueError, match="too large"):
        chatgpt.parse(buf.getvalue())


@pytest.mark.parametrize("data", [
    b'[{"uuid": "u", "chat_messages": null}]',  # was detected as claude, then crashed
    b"[]",  # matches both formats
    b'[{"conversation_id": "c", "current_node": null, "mapping": {}, "uuid": "u", "chat_messages": []}]',
])
def test_detect_rejects_bad_or_ambiguous(data):
    with pytest.raises(ValueError, match="unrecognized export"):
        ingest.detect(data)


def test_detect():
    assert ingest.detect((GOLDEN / "chatgpt_conversations.json").read_bytes()) == "chatgpt"
    assert ingest.detect((GOLDEN / "claude_conversations.json").read_bytes()) == "claude"
    with pytest.raises(ValueError, match="unrecognized export"):
        ingest.detect(b'[{"foo": 1}]')
    with pytest.raises(ValueError):
        ingest.detect(b"not json")


@pytest.mark.parametrize("pid", [f"p{i:02}" for i in range(1, 11)])
def test_fixture_exports(pid):
    labels = json.loads((PATIENTS / pid / "labels.json").read_text())
    msgs = []
    for source, parse in (("chatgpt", chatgpt.parse), ("claude", claude.parse)):
        data = (PATIENTS / pid / source / "conversations.json").read_bytes()
        assert ingest.detect(data) == source
        msgs += parse(data)
    ids = {m.id for m in msgs}
    assert {f["message_id"] for f in labels["facts"]} <= ids
    assert {i for i in labels["injection_message_ids"]} <= ids
    assert all(m.timestamp is not None for m in msgs)
