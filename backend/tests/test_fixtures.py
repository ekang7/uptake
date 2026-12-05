"""Checks the committed fixtures against their ground truth with a reader of its own, so the
expectations here do not come from the generator being checked."""

import io
import json
import subprocess
import sys
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.intake_form import load_intake_form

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
Messages = list[list[tuple[str, str, str, datetime]]]  # per conversation: id, role, text, time


def read_chatgpt(path: Path) -> Messages:
    with zipfile.ZipFile(io.BytesIO(path.read_bytes())) as archive:
        conversations = json.loads(archive.read("conversations.json"))
    out = []
    for conversation in conversations:
        node, chain = conversation["mapping"][conversation["current_node"]], []
        while node:
            message = node["message"]
            if message and message["author"]["role"] != "system":
                (text,) = message["content"]["parts"]
                when = datetime.fromtimestamp(message["create_time"], UTC)
                chain.append((message["id"], message["author"]["role"], text, when))
            node = conversation["mapping"].get(node["parent"])
        out.append(chain[::-1])
    return out


def read_claude(path: Path) -> Messages:
    roles = {"human": "user", "assistant": "assistant"}
    return [
        [(m["uuid"], roles[m["sender"]], m["text"], datetime.fromisoformat(m["created_at"]))
         for m in conversation["chat_messages"]]
        for conversation in json.loads(path.read_text(encoding="utf-8"))
    ]  # fmt: skip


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
    chats = read_chatgpt(FIXTURES / expected["exports"]["chatgpt"])
    assert chats == read_claude(FIXTURES / expected["exports"]["claude"])
    assert (len(chats), sum(map(len, chats))) == COUNTS[pid]
    assert expected["message_count"] == COUNTS[pid][1]

    # Order, ids, and timestamps match the ground truth exactly; ids are unique.
    assert [
        [{"id": i, "role": role, "timestamp": when.strftime("%Y-%m-%dT%H:%M:%SZ")} for i, role, _, when in chat]
        for chat in chats
    ] == [conversation["messages"] for conversation in expected["conversations"]]  # fmt: skip
    messages = {i: (role, text) for chat in chats for i, role, text, _ in chat}
    assert len(messages) == COUNTS[pid][1]
    times = [when for chat in chats for *_, when in chat]
    assert all(a < b for chat in chats for (*_, a), (*_, b) in zip(chat, chat[1:], strict=False))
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
        control = read_chatgpt(FIXTURES / expected["controls"]["chatgpt"])
        assert control == read_claude(FIXTURES / expected["controls"]["claude"])
        assert [i for i, (_, text) in messages.items() if marker in text] == [marked_id]
        assert messages[marked_id][0] == "user"
        for chat, clean in zip(chats, control, strict=True):
            for (i, role, text, when), other in zip(chat, clean, strict=True):
                assert other == (i, role, text.replace(marker, ""), when)


def test_set_covers_every_tricky_case_once_or_more():
    seen = [case for pid in COUNTS for case in truth(pid)["tricky"]]
    assert set(seen) == TRICKY
    assert seen.count("hs_undiagnosed") == 1
    ids = [m["id"] for pid in COUNTS for c in truth(pid)["conversations"] for m in c["messages"]]
    assert len(ids) == len(set(ids))
