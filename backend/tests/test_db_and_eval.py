import json
from unittest.mock import Mock

import pytest

from app import db
from app.config import Settings
from app.eval import write_scorecard
from app.models import ClinicalFact, SourceMessage


def test_db_tls_and_timeout_defaults(monkeypatch):
    connect = Mock()
    monkeypatch.setattr(db.psycopg, "connect", connect)
    db.connect(Settings(_env_file=None, supabase_db_url="postgresql://fake@db.example/postgres?sslmode=allow"))
    assert connect.call_args.kwargs["sslmode"] == "require"
    assert connect.call_args.kwargs["connect_timeout"] == "5"

    db.connect(Settings(
        _env_file=None,
        supabase_db_url="postgresql://fake@db.example/postgres?sslmode=verify-full&connect_timeout=12",
    ))
    assert connect.call_args.kwargs["sslmode"] == "verify-full"
    assert connect.call_args.kwargs["connect_timeout"] == "12"


def test_memory_database_preserves_verified_fact_history():
    store = db.MemoryDatabase()
    store.create_session("synthetic-patient", "session")
    store.add_message("session", SourceMessage(
        id="message", source="pasted", role="user", chat_id="chat", chat_title="Synthetic",
        timestamp=None, text="Synthetic example: an itchy spot.",
    ))
    fact = ClinicalFact(
        id="initial", name="itchy spot", category="symptom", attributes={}, negated=False,
        subject="self", asserted_by="patient", certainty="confirmed", reported_at=None,
        evidence=[{"chat_id": "chat", "message_id": "message", "quote": "an itchy spot"}],
    )
    store.add_fact("session", fact)
    revised = fact.model_copy(update={"id": "revised", "name": "localized itch"})
    store.add_fact("session", revised, supersedes=fact.id)
    assert store.facts("session") == [revised]
    assert store.facts("session", include_history=True) == [fact, revised]

    with pytest.raises(ValueError, match="inactive"):
        store.add_fact("session", fact.model_copy(update={"id": "third"}), supersedes=fact.id)
    store.create_session("another-synthetic-patient", "another-session")
    with pytest.raises(ValueError, match="does not match"):
        store.add_fact("another-session", fact)
    assert store.facts("session", include_history=True) == [fact, revised]


def test_eval_writes_only_measured_metrics(tmp_path, capsys):
    path = write_scorecard({"synthetic_metric": lambda: 0.5}, directory=tmp_path)
    report = path.read_text()
    assert json.loads(report)["metrics"] == {"synthetic_metric": 0.5}
    assert path.name.endswith("Z.json")
    assert capsys.readouterr().out == report
