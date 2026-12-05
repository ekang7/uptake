"""Upload to rendered summary on fixtures/patients/p01, through the API, with stubbed agents."""

import json
import sys
from datetime import datetime
from importlib.util import find_spec
from types import SimpleNamespace as NS

from app.llm import ROOT
from app.models import SourceMessage
from test_api import AUTH, client, repo  # noqa: F401 (fixtures)
from test_orchestrator import Stubs

P01 = ROOT / "fixtures" / "patients" / "p01"


def _claude(data):
    """Stands in until app.ingest.claude is on this branch."""
    return [
        SourceMessage(id=m["uuid"], source="claude", chat_id=c["uuid"], chat_title=c["name"],
                      role="user" if m["sender"] == "human" else "assistant",
                      timestamp=datetime.fromisoformat(m["created_at"]), text=m["text"])
        for c in json.loads(data) for m in c["chat_messages"]
    ]


def test_p01(client, repo, monkeypatch):  # noqa: F811
    stubs = Stubs(monkeypatch, parsers=False)
    if find_spec("app.ingest") is None or find_spec("app.ingest.claude") is None:
        monkeypatch.setitem(sys.modules, "app.ingest.claude", NS(parse=_claude))
    data = (P01 / "claude" / "conversations.json").read_bytes()
    # Twice on one app: a finished intake must not get in the way of the next.
    first = _intake(client, stubs, data)
    assert _intake(client, stubs, data) != first


def _intake(client, stubs, data) -> str:
    stubs.calls.clear()
    res = client.post("/sessions", data={"source": "claude"}, files={"file": ("c.json", data)})
    at = f"/sessions/{res.json()['session_id']}"
    chats = client.get(f"{at}/conversations").json()["conversations"]
    chosen = [c["chat_id"] for c in chats[:-1]]
    state = client.post(f"{at}/selection", json={"chat_ids": chosen}).json()["state"]

    expected = {m["uuid"] for c in json.loads(data) if c["uuid"] in chosen for m in c["chat_messages"]}
    assert {i for s, i in stubs.calls if s == "extract"} == expected
    assert [s for s, _ in stubs.calls] == ["extract"] * len(expected)

    sent = 0
    while state == "QUESTIONING":
        sent += 1
        batch = client.get(f"{at}/questions").json()
        assert len(batch["history"]) == sent - 1
        body = {"answers": [{"question_id": batch["questions"][0]["id"], "value": "ok"}]}
        state = client.post(f"{at}/answers", json=body).json()["state"]
    assert (sent, state) == (20, "COMPLETE")
    assert client.get(f"{at}/questions").json()["state"] == "RENDERED"
    view = client.get(f"{at}/provider").json()
    assert len(view["questions"]) == len(view["answers"]) == 20
    texts = {m["id"]: m["text"] for m in view["messages"]}
    assert all(e["quote"] in texts[e["message_id"]] for f in view["facts"] for e in f["evidence"])
    return at
