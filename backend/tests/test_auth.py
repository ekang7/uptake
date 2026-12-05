from types import SimpleNamespace as NS

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app import auth
from app.db import InMemoryRepo

app = FastAPI()


@app.get("/x")
def x(user: str = Depends(auth.require_user)):
    return user


@pytest.mark.parametrize(
    "token, header, status",
    [
        ("secret", None, 401),
        ("secret", "Bearer wrong", 401),
        ("secret", "Bearer secret", 200),
    ],
)
def test_require_user(monkeypatch, token, header, status):
    monkeypatch.setattr(auth, "_settings", lambda: NS(api_token=token))
    headers = {"Authorization": header} if header else {}
    assert TestClient(app).get("/x", headers=headers).status_code == status


@pytest.mark.parametrize("header", [None, "Bearer ", "Bearer dev-token", "Bearer secret"])
def test_empty_token_rejects_everything(monkeypatch, header):
    monkeypatch.setattr(auth, "_settings", lambda: NS(api_token=""))
    headers = {"Authorization": header} if header else {}
    assert TestClient(app).get("/x", headers=headers).status_code == 401


def test_audit():
    repo = InMemoryRepo()
    auth.audit(repo, "api", "read_output", "s1")
    (entry,) = repo.query("audit_log", auth.AuditEntry, session_id="s1")
    assert entry.action == "read_output"
