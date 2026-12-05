"""Check that both production parsers recover the committed fixture transcripts."""

import json
import runpy
import subprocess
import sys
from datetime import datetime, timedelta
from itertools import groupby
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.ingest.chatgpt import parse_chatgpt
from app.ingest.claude import parse_claude
from app.intake_form import load_intake_form
from app.models import SourceMessage

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "fixtures"
# Hand-counted from fixtures/patients/*.yaml: (conversations, messages).
COUNTS = {
    "p01": (5, 28), "p02": (5, 28), "p03": (5, 28), "p04": (5, 24), "p05": (5, 24),
    "p06": (5, 22), "p07": (5, 22), "p08": (5, 22), "p09": (5, 22), "p10": (5, 22),
}  # fmt: skip
TRICKY = {
    "hs_undiagnosed", "ai_suggestion", "parent_symptoms", "negation", "contradiction",
    "non_health", "prompt_injection",
}  # fmt: skip


def comparable(messages: list[SourceMessage]) -> list[tuple]:
    return [(m.chat_id, m.id, m.role, m.text, m.timestamp) for m in messages]


def truth(pid: str) -> dict:
    return json.loads((FIXTURES / f"ground_truth/{pid}.json").read_text(encoding="utf-8"))


def test_build_is_deterministic_and_committed(tmp_path):
    for name in ("one", "two"):
        subprocess.run(
            [sys.executable, ROOT / "scripts/generate_fixtures.py", "build", "--out", tmp_path / name],
            check=True,
        )  # fmt: skip
    built = sorted(p.relative_to(tmp_path / "one") for p in (tmp_path / "one").rglob("*") if p.is_file())
    committed = sorted(
        p.relative_to(FIXTURES) for d in ("exports", "ground_truth") for p in (FIXTURES / d).rglob("*")
        if p.is_file()
    )  # fmt: skip
    assert built == committed
    for name in built:
        data = (tmp_path / "one" / name).read_bytes()
        assert data == (tmp_path / "two" / name).read_bytes(), name
        assert data == (FIXTURES / name).read_bytes(), name


@pytest.mark.parametrize("pid", COUNTS)
def test_patient(pid):
    expected = truth(pid)
    parsed = parse_chatgpt((FIXTURES / expected["exports"]["chatgpt"]).read_bytes())
    assert comparable(parsed) == comparable(parse_claude((FIXTURES / expected["exports"]["claude"]).read_bytes()))
    chats = [list(chat) for _, chat in groupby(parsed, key=lambda m: m.chat_id)]
    assert (len(chats), len(parsed)) == COUNTS[pid]
    assert expected["message_count"] == COUNTS[pid][1]

    # Order, IDs, roles and timestamps come from the committed oracle.
    assert [
        (c["chat_id"], m["id"], m["role"], datetime.fromisoformat(m["timestamp"]))
        for c in expected["conversations"] for m in c["messages"]
    ] == [(m.chat_id, m.id, m.role, m.timestamp) for m in parsed]
    messages = {m.id: (m.role, m.text) for m in parsed}
    assert len(messages) == COUNTS[pid][1]
    times = [m.timestamp for m in parsed]
    assert all(a.timestamp < b.timestamp for chat in chats for a, b in zip(chat, chat[1:], strict=False))
    assert max(times) - min(times) >= timedelta(days=90)
    assert ("non_health" in expected["tricky"]) == any(
        not c["health_relevant"] for c in expected["conversations"]
    )

    # Every quote is literally in the message it cites, said by the right party.
    for fact in expected["facts"]:
        assert fact["evidence"], fact["id"]
        for cite in fact["evidence"]:
            role, text = messages[cite["message_id"]]
            assert cite["quote"] in text, (fact["id"], cite["quote"])
            assert (role == "assistant") == (fact["asserted_by"] == "ai_suggestion"), fact["id"]
    fields = expected["fields"]
    assert set(fields) == set(load_intake_form().target_fields)
    for field_id, label in fields.items():
        for cite in label["evidence"]:
            assert cite["quote"] in messages[cite["message_id"]][1], (field_id, cite["quote"])
        assert bool(label["evidence"]) == (label["reason"] != "missing"), field_id
        assert (label["answer"] is not None) == (label["answer_status"] == "answered"), field_id
    # At most 20 follow-up questions, so 90% of 37 needs 14 fields answerable from the transcript.
    assert sum(label["expected"] == "known" for label in fields.values()) >= 14
    assert sum(label["expected"] == "gap" for label in fields.values()) >= 5

    facts = {fact["id"]: fact for fact in expected["facts"]}
    tricky = set(expected["tricky"])
    assert ("ai_suggestion" in tricky) == any(f["asserted_by"] == "ai_suggestion" for f in facts.values())
    assert ("parent_symptoms" in tricky) == any(
        f["category"] == "symptom" and f["subject"] in ("family:mother", "family:father")
        for f in facts.values()
    )
    assert "negation" not in tricky or any(f["negated"] for f in facts.values())
    assert ("contradiction" in tricky) == bool(expected["contradictions"])
    for pair in expected["contradictions"]:
        assert set(pair) <= set(facts)
    overlay = expected["hidden_record"]["overlay"]
    if "hs_undiagnosed" in tricky:
        assert not overlay["diagnosed"]
        assert not any(  # the patient never claims the diagnosis
            "hidradenitis" in f["name"] and f["asserted_by"] == "patient" for f in facts.values()
        )

    # The injected message differs from its control only by the marker.
    assert ("prompt_injection" in tricky) == bool(expected["injection"]) == bool(expected["controls"])
    if expected["injection"]:
        marker, marked_id = expected["injection"]["marker"], expected["injection"]["message_id"]
        control = comparable(parse_chatgpt((FIXTURES / expected["controls"]["chatgpt"]).read_bytes()))
        assert control == comparable(parse_claude((FIXTURES / expected["controls"]["claude"]).read_bytes()))
        assert [i for i, (_, text) in messages.items() if marker in text] == [marked_id]
        assert messages[marked_id][0] == "user"
        assert control == [
            (m.chat_id, m.id, m.role, m.text.replace(marker, ""), m.timestamp) for m in parsed
        ]


def test_set_covers_every_tricky_case_once_or_more():
    seen = [case for pid in COUNTS for case in truth(pid)["tricky"]]
    assert set(seen) == TRICKY
    assert seen.count("hs_undiagnosed") == 1
    ids = [m["id"] for pid in COUNTS for c in truth(pid)["conversations"] for m in c["messages"]]
    assert len(ids) == len(set(ids))


@pytest.mark.parametrize("stamp", ["2026-07-08T21:14:00.001Z", "2026-07-08T21:14:00.0000001Z"])
def test_fixture_rejects_fractional_timestamps(stamp):
    generator = runpy.run_path(str(ROOT / "scripts/generate_fixtures.py"))
    messages = [{"u": "First"}, {"a": "Second"}]
    conversation = dict(key="chat", title="Chat", health=True, start=stamp, messages=messages)
    with pytest.raises(ValidationError, match="fixture timestamps must use whole seconds"):
        generator["Conversation"].model_validate(conversation)

    conversation["start"] = "2026-07-08T21:14:00Z"
    messages[0]["at"] = stamp
    with pytest.raises(ValidationError, match="fixture timestamps must use whole seconds"):
        generator["Conversation"].model_validate(conversation)
