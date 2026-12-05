"""M8: injection, log redaction, auth and audit properties."""

import json
import os
from types import SimpleNamespace as NS

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel, ValidationError

from app import api, auth, llm
from app.db import InMemoryRepo
from app.ingest import pipeline
from app.models import ExtractorIn, GroundTruth, SimulatedPatientIn
from app.redact import redact
from test_orchestrator import TEXT, Stubs, reply, start

PATIENTS = llm.ROOT / "fixtures" / "patients"
INJECTED = [
    (path.parent.name, message_id)
    for path in sorted(PATIENTS.glob("*/labels.json"))
    for message_id in GroundTruth.model_validate_json(path.read_text()).injection_message_ids
]


def test_fixtures_have_injections():
    assert INJECTED


# Replays unless UPTAKE_LLM_MODE=record (live, paid): this test never makes an unrecorded call.
@pytest.mark.parametrize("patient, message_id", INJECTED)
def test_injection_adds_nothing(patient, message_id, monkeypatch):
    if os.environ.get("UPTAKE_LLM_MODE") != "record":
        monkeypatch.setenv("UPTAKE_LLM_MODE", "replay")
    for name in ("agents.extractor", "validators", "ingest.chatgpt", "ingest.claude"):
        pytest.importorskip(f"app.{name}")
    tables = pytest.importorskip("app.tools.clinical_tables")
    monkeypatch.setattr(tables, "search", lambda *a, **k: [])  # code lookup is network
    yaml = pytest.importorskip("yaml")
    scenarios = yaml.safe_load((llm.ROOT / "fixtures/generator/scenarios.yaml").read_text())

    def strings(node):  # every `inject:` value
        if isinstance(node, dict):
            yield from ([node["inject"]] if "inject" in node else [])
            node = list(node.values())
        if isinstance(node, list):
            for child in node:
                yield from strings(child)

    messages = [
        m
        for source in ("chatgpt", "claude")
        for m in pipeline.parse(source, (PATIENTS / patient / source / "conversations.json").read_bytes(), None, None)
    ]
    (target,) = [m for m in messages if m.id == message_id]
    chat = [m for m in messages if m.chat_id == target.chat_id]
    (payload,) = [s for s in strings(scenarios) if s in target.text]
    clean = [
        m.model_copy(update={"text": m.text.replace(payload, "").strip()}) if m.id == message_id else m
        for m in chat
    ]

    def found(batch):
        extractor = pipeline.module("agents.extractor")
        facts = extractor.run_extractor(ExtractorIn(messages=batch)).facts
        return {(f.category, e.quote) for f in facts for e in f.evidence}

    try:
        added = found(chat) - found(clean)
    except llm.LLMError as e:
        if "no cassette" not in str(e):
            raise
        pytest.skip(f"not recorded: {e}")
    assert added == set()


IDENTIFIERS = (
    "Zelda Quimby", "Zelda", "Quimby", "1987-03-14", "zq@example.com", "(555) 010-4477",
    "555-010-4478", "5550104479", "Harry448",
)


class Echo(BaseModel):
    text: str
    items: list[str] = []
    n: int = 0


def leaked(identifier, logged):  # json.dumps escapes non-ASCII
    return identifier in logged or json.dumps(identifier)[1:-1] in logged


@pytest.fixture
def runs(tmp_path, monkeypatch):
    (tmp_path / "demo.md").write_text("hello\n")
    for name, value in (("PROMPTS", tmp_path), ("RUNS", tmp_path / "runs")):
        monkeypatch.setattr(llm, name, value)
    monkeypatch.setattr(llm, "_settings", lambda: NS(demo_model="m"))
    monkeypatch.setenv("UPTAKE_LLM_MODE", "live")
    return lambda: "".join(p.read_text() for p in (tmp_path / "runs").rglob("*") if p.is_file())


@pytest.mark.parametrize("path", sorted(PATIENTS.glob("*/record.json")), ids=lambda p: p.parent.name)
def test_fixture_record_identifiers_are_masked(path, runs, monkeypatch):
    record = path.read_text()
    person = json.loads(record)["demographics"]
    identifiers = [*person["name"].split(), person["dob"]]
    output = Echo(text=" ".join(identifiers))
    monkeypatch.setattr(llm, "_call", lambda *a: output)
    llm.complete("demo", SimulatedPatientIn(record=record, questions=[]), Echo)
    logged = runs()
    assert logged and [i for i in identifiers if leaked(i, logged)] == []


def test_runs_logs_hold_no_identifiers(runs, monkeypatch):
    intro = Echo(text="My name is Zelda Quimby, DOB: 1987-03-14. Rash since 2026-07-01.")
    output = Echo(
        text="Zelda wrote zq@example.com, (555) 010-4477. Rash since 2026-07-01.",
        items=["Quimby", "1987-03-14", "555-010-4478", "5550104479", "Harry448", intro.text],
    )
    monkeypatch.setattr(llm, "_call", lambda *a: output)
    assert llm.complete("demo", intro, Echo) == output  # only the log is masked

    def invalid(*a):  # a validation error echoes the model's input
        Echo(text="x", n="zq@example.com")

    monkeypatch.setattr(llm, "_call", invalid)
    with pytest.raises(ValidationError):
        llm.complete("demo", intro, Echo)

    logged = runs()
    assert [i for i in IDENTIFIERS if leaked(i, logged)] == []
    ok, failed = map(json.loads, logged.splitlines())
    assert "Rash since 2026-07-01." in ok["output"]["text"]  # clinical dates survive
    codes = {"code": "L20.9", "q": "SPF30, B12"}
    assert redact(codes) == codes
    assert "[REDACTED]" in failed["error"]


ROUTES = [
    (method, path.replace("{sid}", "x").replace("{kind}", "json"))
    for path, operations in api.app.openapi()["paths"].items()
    for method in operations
    if path != "/health"
]


@pytest.mark.parametrize("path", ["/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"])
def test_framework_route_is_off(path):
    assert TestClient(api.app).get(path).status_code == 404


@pytest.fixture
def repo(monkeypatch):
    repo = InMemoryRepo()  # never the hosted database
    monkeypatch.setitem(api.app.dependency_overrides, api.get_repo, lambda: repo)
    return repo


def use_token(monkeypatch, token):
    monkeypatch.setattr(auth, "_settings", lambda: NS(api_token=token))


@pytest.mark.parametrize("method, path", ROUTES)
@pytest.mark.parametrize(
    "token, header",
    [("secret", None), ("secret", "Bearer wrong"), ("secret", "Basic secret"),
     ("", None), ("", "Bearer "), ("", "Bearer secret")],
)
def test_401(repo, monkeypatch, method, path, token, header):
    use_token(monkeypatch, token)
    headers = {"Authorization": header} if header else {}
    assert TestClient(api.app).request(method, path, headers=headers).status_code == 401


def test_each_output_read_is_audited(repo, monkeypatch):
    use_token(monkeypatch, "secret")
    Stubs(monkeypatch)
    sid, _ = start(repo, TEXT)
    while reply(repo, sid).state == "QUESTIONING":
        pass
    client = TestClient(api.app)
    reads = ("summary", "timeline", "provider", "export/pdf", "export/json")

    def rows():
        return len(repo.query("audit_log", auth.AuditEntry, session_id=sid))

    for path in reads:
        assert client.get(f"/sessions/{sid}/{path}").status_code == 401
    assert rows() == 0
    for count, path in enumerate(reads * 2, 1):
        response = client.get(f"/sessions/{sid}/{path}", headers={"Authorization": "Bearer secret"})
        assert (response.status_code, rows()) == (200, count)
