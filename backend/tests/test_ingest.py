import json
import traceback
from datetime import date, UTC, datetime
from io import BytesIO
from zipfile import ZipFile

import pytest

from app.ingest import common
from app.ingest.chatgpt import parse_chatgpt
from app.ingest.claude import parse_claude
from app.ingest.paste import parse_pasted


def export_zip(value, *names):
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        for name in names or ("conversations.json",):
            archive.writestr(name, json.dumps(value))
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


@pytest.mark.parametrize("hidden", [
    {"metadata": {"is_visually_hidden_from_conversation": True}},
    {"message": {"id": "internal", "author": {"role": "assistant"},
                  "content": {"content_type": "thoughts", "text": "private"}}},
    {"message": {"id": "internal", "author": {"role": "assistant"},
                  "content": {"content_type": "user_editable_context", "text": "private"}}},
    {"message": {"id": "internal", "author": {"role": "assistant"},
                  "content": {"content_type": "model_editable_context", "text": "private"}}},
])
def test_chatgpt_skips_hidden_and_internal_nodes_along_parent_chain(hidden):
    mapping = {
        "visible-user": {"parent": None, "message": {"id": "u", "author": {"role": "user"},
                        "content": {"parts": ["hello"]}}},
        "hidden": {**hidden, "parent": "visible-user"},
        "visible-assistant": {"parent": "hidden", "message": {"id": "a", "author": {"role": "assistant"},
                                "content": {"parts": ["reply"]}}},
    }
    result = parse_chatgpt(export_zip([{"id": "c", "current_node": "visible-assistant", "mapping": mapping}]))
    assert [(item.id, item.text) for item in result] == [("u", "hello"), ("a", "reply")]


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


def chatgpt_conversation(**message_fields):
    item = {"id": "m", "author": {"role": "user"}, "content": {"parts": ["text"]}}
    item.update(message_fields)
    return {"id": "c", "current_node": "m", "mapping": {"m": {"parent": None, "message": item}}}


@pytest.mark.parametrize("current", [None, ""])
def test_chatgpt_requires_selected_node(current):
    conversation = chatgpt_conversation()
    conversation["current_node"] = current
    with pytest.raises(ValueError, match="invalid current_node"):
        parse_chatgpt(export_zip([conversation]))
    del conversation["current_node"]
    with pytest.raises(ValueError, match="missing current_node"):
        parse_chatgpt(export_zip([conversation]))


@pytest.mark.parametrize("parent", ["m", "missing"])
def test_chatgpt_rejects_invalid_selected_branch(parent):
    conversation = chatgpt_conversation()
    conversation["mapping"]["m"]["parent"] = parent
    with pytest.raises(ValueError, match="invalid selected branch"):
        parse_chatgpt(export_zip([conversation]))


def test_chatgpt_preserves_text_across_export_conversations():
    first = chatgpt_conversation(content={"content_type": "code", "text": "  code  "})
    second = chatgpt_conversation(id="next", content={"parts": [
        {"content_type": "image_asset_pointer"}, {"text": "caption"}, " ", "reply",
    ]})
    second["id"] = "next-chat"
    result = parse_chatgpt(export_zip([first, second], "conversations.json", "chat.html"))
    assert [(m.chat_id, m.text) for m in result] == [("c", "  code  "), ("next-chat", "caption\n \nreply")]


@pytest.mark.parametrize("content", [{"unknown": "private chat"}, {"parts": [42]}, {"parts": "text"}])
def test_chatgpt_rejects_unrecognized_content(content):
    with pytest.raises(ValueError, match="unsupported format: invalid message"):
        parse_chatgpt(export_zip([chatgpt_conversation(content=content)]))


@pytest.mark.parametrize("value", [10**100, float("inf"), "private chat", True])
def test_timestamp_errors_do_not_quote_input(value):
    with pytest.raises(ValueError, match="^invalid timestamp$") as err:
        parse_chatgpt(export_zip([chatgpt_conversation(create_time=value)]))
    assert "private chat" not in "".join(traceback.format_exception(err.value))


def test_model_validation_errors_do_not_quote_input():
    conversation = chatgpt_conversation()
    conversation["title"] = {"private chat": "synthetic"}
    with pytest.raises(ValueError, match="invalid source message fields") as err:
        parse_chatgpt(export_zip([conversation]))
    assert "private chat" not in "".join(traceback.format_exception(err.value))


@pytest.mark.parametrize("parse", [parse_chatgpt, parse_claude])
def test_archives_require_one_exact_bounded_member(parse, monkeypatch):
    with pytest.raises(ValueError, match="one bounded"):
        parse(export_zip([], "../conversations.json"))
    with pytest.warns(UserWarning, match="Duplicate name"):
        duplicated = export_zip([], "conversations.json", "conversations.json")
    with pytest.raises(ValueError, match="one bounded"):
        parse(duplicated)
    monkeypatch.setattr(common, "MAX_JSON_BYTES", 1)
    with pytest.raises(ValueError, match="one bounded"):
        parse(export_zip([]))


@pytest.mark.parametrize("encode", [export_zip, lambda value: json.dumps(value).encode()])
def test_claude_export_parses_conversations_and_rejects_cross_chat_duplicates(encode):
    first = {"uuid": "c1", "chat_messages": [
        {"uuid": "m1", "sender": "human", "text": "  legacy text  ", "content": [],
         "created_at": "2024-01-02T03:04:05"}
    ]}
    second = {"uuid": "c2", "chat_messages": [
        {"uuid": "m2", "sender": "assistant", "content": "reply"}
    ]}
    result = parse_claude(encode([first, second]))
    assert [(m.chat_id, m.id, m.text) for m in result] == [
        ("c1", "m1", "  legacy text  "), ("c2", "m2", "reply")
    ]
    assert result[0].timestamp == datetime(2024, 1, 2, 3, 4, 5, tzinfo=UTC)
    second["chat_messages"][0]["uuid"] = "m1"
    with pytest.raises(ValueError, match="duplicate message identity"):
        parse_claude(encode([first, second]))


def test_claude_bounds_raw_json_before_decoding(monkeypatch):
    monkeypatch.setattr(common, "MAX_JSON_BYTES", 1)
    with pytest.raises(ValueError, match="JSON exceeds size limit"):
        parse_claude(b"[]")


def test_claude_rejects_malformed_text_blocks():
    with pytest.raises(ValueError, match="invalid message block"):
        parse_claude({"uuid": "c", "chat_messages": [
            {"uuid": "m", "sender": "human", "content": [{"type": "text", "text": 7}]}
        ]})


def test_pasted_identities_distinguish_identical_text():
    first = parse_pasted("same text")[0]
    second = parse_pasted("same text")[0]
    assert first.id != second.id
    assert first.chat_id != second.chat_id
    fixed = parse_pasted("same text", paste_id="saved-entry")[0]
    assert fixed.id == fixed.chat_id == "saved-entry"
