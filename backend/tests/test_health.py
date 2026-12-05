from fastapi.testclient import TestClient

from app.api import app
from app.config import Settings


def test_health():
    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_settings_load_dotenv_and_env(tmp_path, monkeypatch):
    env_file = tmp_path / "example.env"
    env_file.write_text(
        "CLASSIFIER_MODEL=example-classifier\nSAFETY_MODEL=example-safety\n"
        "ANTHROPIC_API_KEY=\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("CLASSIFIER_MODEL", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("SAFETY_MODEL", "override-safety")

    settings = Settings(_env_file=env_file)

    assert settings.classifier_model == "example-classifier"
    assert settings.safety_model == "override-safety"
    assert settings.anthropic_api_key is None
