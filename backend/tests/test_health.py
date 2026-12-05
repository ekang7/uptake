import pytest
from fastapi.testclient import TestClient

from app.api import app
from app.config import Settings


def test_health():
    response = TestClient(app).get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.parametrize("value", [None, ""])
def test_api_token_empty_until_configured(monkeypatch, value):
    monkeypatch.delenv("API_TOKEN", raising=False)
    if value is not None:
        monkeypatch.setenv("API_TOKEN", value)
    assert Settings(_env_file=None).api_token == ""
