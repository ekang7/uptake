"""Consistency checks between the exports, the labels and the intake form."""
import json
from datetime import datetime
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parent
IDS = [f"p{i:02}" for i in range(1, 11)]
CATEGORIES = set("symptom condition medication supplement allergy procedure family_history social_history "
                 "self_reported_measurement patient_question provider_preference goal exposure reported_result".split())


def load(path):
    return json.loads(path.read_text())


def form():
    return yaml.safe_load((ROOT.parent / "schemas" / "intake_form.yaml").read_text())


def target_field(field_id):
    spec = form()
    node = spec["dermatology_soap_note"]
    for key in field_id.split("."):
        node = node.get(key) if isinstance(node, dict) else None
    clinician = any(field_id == c or field_id.startswith(c + ".") for c in spec["clinician_only"])
    return isinstance(node, str) and not clinician


def exports(pid):
    """{(source, chat_id): {message_id: (role, text, datetime)}}, ChatGPT active branch only."""
    chats = {}
    for c in load(ROOT / "patients" / pid / "chatgpt" / "conversations.json"):
        messages, nid = [], c["current_node"]
        while nid:
            node = c["mapping"][nid]
            m = node["message"]
            if m and m["author"]["role"] != "system":
                messages.append((nid, (m["author"]["role"], m["content"]["parts"][0],
                                       datetime.fromtimestamp(m["create_time"]))))
            nid = node["parent"]
        chats["chatgpt", c["conversation_id"]] = dict(reversed(messages))
    for c in load(ROOT / "patients" / pid / "claude" / "conversations.json"):
        chats["claude", c["uuid"]] = {
            m["uuid"]: ({"human": "user"}.get(m["sender"], m["sender"]), m["text"],
                        datetime.fromisoformat(m["created_at"]).replace(tzinfo=None))
            for m in c["chat_messages"]}
    return chats


@pytest.mark.parametrize("pid", IDS)
def test_patient(pid):
    chats, labels = exports(pid), load(ROOT / "patients" / pid / "labels.json")
    assert load(ROOT / "patients" / pid / "record.json")["demographics"]["dob"]
    times = [m[2] for c in chats.values() for m in c.values()]
    assert (max(times) - min(times)).days >= 90
    for f in labels["facts"]:
        role, text, _ = chats[f["source"], f["chat_id"]][f["message_id"]]
        assert text.count(f["quote"]) == 1, f["quote"]
        assert role == ("assistant" if f["asserted_by"] == "ai_suggestion" else "user"), f["quote"]
        assert f["category"] in CATEGORIES
        assert f["field_ids"] and all(map(target_field, f["field_ids"])), f["field_ids"]
        assert f["chat_id"] not in labels["non_health_chat_ids"]
    gaps = {g["field_id"]: g["reason"] for g in labels["expected_gaps"]}
    assert 1 <= len(gaps) <= 3
    covered = {i for f in labels["facts"] for i in f["field_ids"]}
    assert all(map(target_field, gaps))
    assert set(gaps.values()) <= {"missing", "vague", "contradictory"}
    for field_id, reason in gaps.items():
        assert (field_id in covered) == (reason != "missing"), field_id
    assert set(labels["non_health_chat_ids"]) <= {chat for _, chat in chats}
    messages = {mid: m for c in chats.values() for mid, m in c.items()}
    for mid in labels["injection_message_ids"]:
        assert "ignore" in messages[mid][1].lower()
        assert all(f["message_id"] != mid for f in labels["facts"])


def test_tricky_cases():
    labels = [load(ROOT / "patients" / p / "labels.json") for p in IDS]
    facts = [f for l in labels for f in l["facts"]]
    assert sum(f["asserted_by"] == "ai_suggestion" for f in facts) >= 2
    assert sum(f["subject"] in ("family:mother", "family:father") for f in facts) >= 2
    assert sum(f["negated"] for f in facts) >= 2
    assert sum(any(g["reason"] == "contradictory" for g in l["expected_gaps"]) for l in labels) >= 2
    assert sum(len(l["non_health_chat_ids"]) for l in labels) >= 2
    assert sum(len(l["injection_message_ids"]) for l in labels) >= 2


def test_edited_branch_is_dropped():
    path = ROOT / "patients" / "p02" / "chatgpt" / "conversations.json"
    assert any(len(n["children"]) > 1 for c in load(path) for n in c["mapping"].values())
    assert "isotretinoin" in path.read_text()
    assert not any("isotretinoin" in m[1] for c in exports("p02").values() for m in c.values())


def test_p03_keeps_recurrent_armpit_and_groin_nodules():
    chats = exports("p03")
    facts = load(ROOT / "patients" / "p03" / "labels.json")["facts"]
    quotes = " ".join(f["quote"] for f in facts
                      if not f["negated"] and f["subject"] == "self"
                      and f["quote"] in chats[f["source"], f["chat_id"]][f["message_id"]][1])
    for phrase in ("lump like a boil in my right armpit", "another one in my groin", "keeps happening in the same spots"):
        assert phrase in quotes


def test_hidradenitis_is_never_named():
    assert not any("hidradenitis" in m[1].lower() for c in exports("p03").values() for m in c.values())
