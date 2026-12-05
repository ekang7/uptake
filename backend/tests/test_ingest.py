import json
from datetime import date, UTC, datetime
from io import BytesIO
from zipfile import ZipFile

import pytest

from app.ingest.chatgpt import parse_chatgpt
from app.ingest.claude import parse_claude
from app.ingest.paste import parse_pasted


def export_zip(value):
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("conversations.json", json.dumps(value))
    return stream.getvalue()


def test_chatgpt_follows_selected_branch_and_preserves_ids_and_order():
    messages = {
        "u": {"parent": None, "message": {"id": "provider-u", "author": {"role": "user"},
             "create_time": 1700000000, "content": {"parts": ["hello"]}}},
        "a": {"parent": "u", "message": {"id": "provider-a", "author": {"role": "assistant"},
             "create_time": 1700000060, "content": {"parts": ["selected"]}}},
        "alt": {"parent": "u", "message": {"id": "provider-alt", "author": {"role": "assistant"},
             "create_time": 1700000030, "content": {"parts": ["alternate"]}}},
    }
    result = parse_chatgpt(export_zip([{"id": "chat", "title": "Example", "current_node": "a", "mapping": messages}]))
    assert [item.id for item in result] == ["provider-u", "provider-a"]
    assert [item.text for item in result] == ["hello", "selected"]
    assert [item.timestamp for item in result] == [datetime.fromtimestamp(1700000000, UTC), datetime.fromtimestamp(1700000060, UTC)]


def test_chatgpt_keeps_missing_timestamp_as_none():
    result = parse_chatgpt(export_zip([{"id": "c", "current_node": "m", "mapping": {
        "m": {"parent": None, "message": {"id": "m", "author": {"role": "user"}, "content": {"parts": ["text"]}}}
    }}]))
    assert result[0].timestamp is None


def test_chatgpt_rejects_bad_and_oversized_archives():
    with pytest.raises(ValueError, match="invalid zip"):
        parse_chatgpt(b"not zip")
    with pytest.raises(ValueError, match="size limit"):
        parse_chatgpt(b"x" * (20 * 1024 * 1024 + 1))


def test_duplicate_message_ids_are_rejected():
    mapping = {key: {"parent": parent, "message": {"id": "same", "author": {"role": "user"},
              "content": {"parts": [key]}}} for key, parent in (("one", None), ("two", "one"))}
    with pytest.raises(ValueError, match="duplicate message identity"):
        parse_chatgpt(export_zip([{"id": "c", "current_node": "two", "mapping": mapping}]))


def test_claude_extracts_plain_text_and_iso_timestamp():
    result = parse_claude({"uuid": "c", "name": "Example", "chat_messages": [
        {"uuid": "m1", "sender": "human", "created_at": "2024-01-02T03:04:05Z",
         "content": [{"type": "text", "text": "hello"}, {"type": "tool_use", "name": "x"}]},
        {"uuid": "m2", "sender": "assistant", "content": "reply"},
    ]})
    assert [m.id for m in result] == ["m1", "m2"]
    assert result[0].timestamp == datetime(2024, 1, 2, 3, 4, 5, tzinfo=UTC)
    assert result[1].timestamp is None


def test_unsupported_shapes_are_explicit_without_chat_text():
    with pytest.raises(ValueError, match="unsupported format") as err:
        parse_claude({"uuid": "c", "chat_messages": "bad", "secret": "private chat"})
    assert "private chat" not in str(err.value)


def test_pasted_text_is_exact_and_optional_date_is_supported():
    text = "  quoted text\nwith spacing  "
    undated = parse_pasted(text)[0]
    dated = parse_pasted(text, date(2024, 1, 2))[0]
    assert undated.text == dated.text == text
    assert undated.timestamp is None
    assert dated.timestamp == datetime(2024, 1, 2, tzinfo=UTC)
