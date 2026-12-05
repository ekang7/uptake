import io
import zipfile

import pytest
from fastapi.testclient import TestClient

from app import api, auth
from app.db import InMemoryRepo
from app.models import SourceMessage
from test_orchestrator import Stubs

AUTH = {"Authorization": "Bearer secret"}
ROUTES = [
    ("post", "/sessions"), ("get", "/sessions/x/conversations"), ("post", "/sessions/x/selection"),
    ("get", "/sessions/x/questions"), ("post", "/sessions/x/answers"), ("get", "/sessions/x/summary"),
    ("get", "/sessions/x/timeline"), ("get", "/sessions/x/provider"),
    ("get", "/sessions/x/export/pdf"), ("get", "/sessions/x/export/json"),
]


@pytest.fixture
def repo(monkeypatch):
    repo = InMemoryRepo()
    monkeypatch.setattr(auth, "_settings", lambda: type("S", (), {"api_token": "secret"}))
    monkeypatch.setitem(api.app.dependency_overrides, api.get_repo, lambda: repo)
    return repo


@pytest.fixture
def client(repo):
    return TestClient(api.app, headers=AUTH)


def test_every_route_is_listed():
    served = {(m, p.replace("{sid}", "x")) for p, ops in api.app.openapi()["paths"].items() for m in ops}
    listed = {(m, p.replace("/pdf", "/{kind}").replace("/json", "/{kind}")) for m, p in ROUTES}
    assert served - {("get", "/health")} == listed


@pytest.mark.parametrize("method, path", ROUTES)
def test_401_without_token(repo, method, path):
    assert getattr(TestClient(api.app), method)(path).status_code == 401


def test_binary_upload_arrives_unchanged(client, monkeypatch):
    seen = []

    def parse(data):
        seen.append(data)
        return [SourceMessage(id="m", source="chatgpt", chat_id="c", chat_title="skin",
                              role="user", timestamp=None, text="rash")]

    Stubs(monkeypatch)
    monkeypatch.setitem(__import__("sys").modules, "app.ingest.chatgpt", type("M", (), {"parse": parse}))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr("conversations.json", bytes(range(256)) * 20 + b"\r\n\n\r--end\r\n")
    data = buffer.getvalue()
    res = client.post("/sessions", data={"source": "chatgpt"}, files={"file": ("e.zip", data)})
    assert res.status_code == 200 and seen == [data]


def test_upload_cap_and_malformed_parts(client, monkeypatch):
    Stubs(monkeypatch)
    monkeypatch.setattr(api, "MAX_UPLOAD_BYTES", 4)
    big = client.post("/sessions", data={"source": "claude"}, files={"file": ("c.json", b"12345")})
    assert big.status_code == 413
    for parts in (
        {"source": (None, "claude"), "file": (None, "not a file")},
        {"source": ("s.txt", b"paste")},
        {"source": (None, "paste"), "pasted_text": ("p.txt", b"skin|rash")},
    ):
        assert client.post("/sessions", files=parts).status_code == 422
    nested = b'--b\r\nContent-Type: multipart/mixed; boundary=c\r\n\r\n--c--\r\n--b--\r\n'
    headers = {"Content-Type": "multipart/form-data; boundary=b"}
    assert client.post("/sessions", content=nested, headers=headers).status_code in (400, 422)


def test_flow_errors_and_audit(client, repo, monkeypatch):
    Stubs(monkeypatch)
    assert client.post("/sessions", data={"source": "nope"}).status_code == 422
    assert client.post("/sessions", json={}).status_code == 422
    assert client.get("/sessions/none/questions").status_code == 404

    form = {"source": (None, "paste"), "pasted_text": (None, "skin|rash\r\nrecipes|soup")}
    sid = client.post("/sessions", files=form).json()["session_id"]
    at = f"/sessions/{sid}"
    chats = client.get(f"{at}/conversations").json()["conversations"]
    assert [(c["chat_id"], c["selected"]) for c in chats] == [("skin", True), ("recipes", False)]
    assert client.get(f"{at}/provider").json()["messages"] == []
    assert client.get(f"{at}/summary").status_code == 409
    assert client.post(f"{at}/answers", json={"answers": []}).status_code == 409
    assert client.post(f"{at}/selection", json={"chat_ids": ["zzz"]}).status_code == 422
    assert client.post(f"{at}/selection", json={"chat_ids": ["skin"]}).json()["state"] == "QUESTIONING"
    assert client.post(f"{at}/selection", json={"chat_ids": ["recipes"]}).status_code == 409

    while (batch := client.get(f"{at}/questions").json())["questions"]:
        q = batch["questions"][0]
        assert 1 <= batch["remaining_in_batch"] == len(batch["questions"]) <= 3
        assert batch["working"] is False and "clinical_rationale" not in q
        assert client.post(f"{at}/answers", json={"answers": [{"question_id": q["id"], "value": True}]}).status_code == 422
        good = {"question_id": q["id"], "value": "ok"}
        assert client.post(f"{at}/answers", json={"answers": [good, good]}).status_code == 422
        assert client.post(f"{at}/answers", json={"answers": [good]}).status_code == 200
    assert batch["state"] == "RENDERED" and len(batch["history"]) == 20
    assert set(batch["history"][0]["answer"]) == {"question_id", "value", "terminal"}

    repo._tables["audit_log"].clear()
    for path in ("summary", "timeline", "provider", "export/pdf", "export/json"):
        assert client.get(f"{at}/{path}").status_code == 200
    assert client.get(f"{at}/export/xml").status_code == 404
    actions = [e.action for e in repo.query("audit_log", auth.AuditEntry, session_id=sid)]
    assert actions == ["read_summary", "read_timeline", "read_provider_view", "export_pdf", "export_json"]
    assert [m["chat_id"] for m in client.get(f"{at}/provider").json()["messages"]][0] == "skin"


def test_real_get_repo_serves_every_request_and_keeps_the_memory_repo(monkeypatch):
    monkeypatch.setattr(auth, "_settings", lambda: type("S", (), {"api_token": "secret"}))
    # No dependency override: the real get_repo runs, without a database.
    monkeypatch.setattr(api, "Settings", lambda: type("S", (), {"supabase_db_url": ""}))
    client = TestClient(api.app, headers=AUTH)
    assert [client.get("/sessions/x/questions").status_code for _ in range(3)] == [404] * 3
    assert next(api.get_repo()) is next(api.get_repo())
