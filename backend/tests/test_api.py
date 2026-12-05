from datetime import UTC, datetime

from fastapi.testclient import TestClient

from app.agents.safety import PHYSICAL_ESCALATION
from app.api import create_app, owner_key
from app.db import MemoryDatabase
from app.intake_form import load_intake_form
from app.models import SessionState
from intake_demo import IDENTITIES, PATIENT, PROVIDER, RECORDINGS, STRANGER, app, bearer

QUOTE = "The simulated itch reached 4 out of 10."
HISTORY = "subjective.presenting_concern.history_of_present_illness"
UPLOAD = {"content-type": "application/octet-stream"}


def upload(client: TestClient) -> str:
    response = client.post("/api/intake", content=(RECORDINGS / "conversations.json").read_bytes(), headers=UPLOAD)
    assert response.status_code == 201
    assert [(chat["chat_id"], chat["relevant"]) for chat in response.json()["conversations"]] == [
        ("itch", True), ("urgent", True), ("recipe", False),
    ]
    return f"/api/intake/{response.json()['session_id']}"


def test_recorded_intake_selection_and_exports():
    repo = MemoryDatabase()
    scoped_app = create_app(test_repository=repo, test_identities=IDENTITIES, replay=RECORDINGS,
                            screened_at=datetime(2026, 1, 2, tzinfo=UTC))
    with (
        TestClient(scoped_app, headers=bearer("demo-patient")) as client,
        TestClient(scoped_app, headers=bearer("demo-stranger")) as stranger,
        TestClient(scoped_app, headers=bearer("demo-provider")) as provider,
    ):
        session = upload(client)
        session_id = session.rsplit("/", 1)[1]
        selection = {"chat_ids": ["itch"]}
        assert stranger.post(f"{session}/outputs", json=selection).status_code == 404
        assert client.post(f"{session}/outputs", json={"chat_ids": ["recipe"]}).status_code == 400

        response = client.post(f"{session}/outputs", json=selection)
        assert response.status_code == 200
        output = response.json()
        fields = {field["field_id"]: field["content"] for field in output["summary"]["fields"]}
        assert fields[HISTORY]
        evidence = {fact["id"]: fact["evidence"] for fact in output["facts"]}
        for sentence in fields[HISTORY]:
            assert sentence["fact_ids"]
            assert all(evidence[ident][0]["quote"] == QUOTE for ident in sentence["fact_ids"])
        form = load_intake_form()
        blank_fields = form.leaf_fields.keys() - form.target_fields.keys()
        assert blank_fields
        assert all(fields[field] is None for field in blank_fields)
        assert output["summary"]["open_gaps"]
        assert HISTORY not in {gap["field_id"] for gap in output["summary"]["open_gaps"]}
        assert output["timeline"][0]["severity"] == 4

        assert client.post(f"{session}/outputs", json=selection).json() == output
        assert client.post(f"{session}/outputs", json={"chat_ids": ["urgent"]}).status_code == 409
        assert stranger.get(f"{session}/exports/pdf").status_code == 404
        assert client.get(f"{session}/exports/json").json() == output
        pdf = client.get(f"{session}/exports/pdf")
        assert pdf.headers["cache-control"] == "no-store"
        assert pdf.content.startswith(b"%PDF-")
        assert QUOTE.encode() in pdf.content
        assert client.get(f"{session}/approval").json() == {"approved_at": None}
        assert client.post(f"{session}/approval", headers={"X-Role": "provider"}).status_code == 403
        assert provider.post(f"{session}/approval").status_code == 404
        assert provider.get(f"{session}/outputs").status_code == 404
        assert provider.get(f"{session}/exports/json").status_code == 404
        repo.provider_access.update({(session_id, PROVIDER.id), (session_id, STRANGER.id)})
        assert stranger.get(f"{session}/outputs").status_code == 404
        assert stranger.post(f"{session}/approval").status_code == 403
        assert provider.post(f"{session}/outputs", json=selection).status_code == 404
        assert provider.get(f"{session}/state").status_code == 404
        assert provider.get(f"{session}/outputs").json() == output
        approval = provider.post(f"{session}/approval", json={"summary": "supplied by the client"}).json()
        assert approval["approved_at"]
        assert provider.post(f"{session}/approval").json() == approval
        assert client.get(f"{session}/approval").json() == approval
        assert repo.intake_data(PATIENT.id, session_id, "intake")["approved_by"] == PROVIDER.id
        assert provider.get(f"{session}/exports/json").json() == output
        assert client.get(f"{session}/exports/json").json() == output
        assert client.get(f"{session}/exports/pdf").content == pdf.content
        assert [(sid, actor, action) for sid, actor, action, _ in repo.access_audit] == [
            (session_id, PATIENT.id, "read_output"),
            (session_id, PATIENT.id, "read_output"),
            (session_id, PATIENT.id, "export_json"),
            (session_id, PATIENT.id, "export_pdf"),
            (session_id, PATIENT.id, "read_approval"),
            (session_id, PROVIDER.id, "read_output"),
            (session_id, PATIENT.id, "read_approval"),
            (session_id, PROVIDER.id, "export_json"),
            (session_id, PATIENT.id, "export_json"),
            (session_id, PATIENT.id, "export_pdf"),
        ]
        assert all(at.tzinfo is UTC for *_, at in repo.access_audit)
        assert client.post(f"{session}/outputs", json=selection).json() == output
        assert client.post(f"{session}/outputs", json={"chat_ids": ["urgent"]}).status_code == 409
        assert client.get(f"{session}/approval").json() == approval

        def replace_timeline(saved):
            saved["result"]["timeline"] = []
            return SessionState.RENDERED, saved

        repo.update_intake(PATIENT.id, session_id, replace_timeline)
        assert client.get(f"{session}/approval").json() == {"approved_at": None}
        assert provider.post(f"{session}/approval").json()["approved_at"]
        repo.provider_access.remove((session_id, PROVIDER.id))
        assert provider.get(f"{session}/outputs").status_code == 404
        assert provider.post(f"{session}/approval").status_code == 404


def test_recorded_escalation_stops_intake():
    with TestClient(app, headers=bearer("demo-patient")) as client:
        session = upload(client)
        response = client.post(f"{session}/outputs", json={"chat_ids": ["itch", "urgent"]})
        assert response.status_code == 200
        assert response.json()["escalation"] == [PHYSICAL_ESCALATION]
        assert response.json()["red_flags"][0]["status"] == "escalated"
        assert "summary" not in response.json()
        assert client.get(f"{session}/exports/pdf").status_code == 404
        assert client.post(f"{session}/approval", headers=bearer("demo-provider")).status_code == 409


def test_paste_and_bounded_inputs():
    with TestClient(app, headers=bearer("demo-patient")) as client:
        response = client.post("/api/intake", json={"text": QUOTE, "date": "2026-01-02"})
        assert response.status_code == 201
        assert response.json()["conversations"][0]["relevant"] is True
        response = client.post("/api/intake", json={"text": " "})
        assert response.status_code == 400
        assert response.json() == {"detail": "Invalid conversation input."}
        assert client.post("/api/intake", content=b"x" * (8 * 1024 * 1024 + 1), headers=UPLOAD).status_code == 413


def test_legacy_cookie_requires_identity_and_can_only_claim_once():
    repo = MemoryDatabase()
    session_id = "legacy-session"
    legacy_owner = owner_key("old-cookie")
    repo.create_session(legacy_owner, session_id, review=[])
    saved = {"selection": ["test"], "approved_at": "2026-01-01T00:00:00Z", "result": {
        "summary": {"fields": [], "open_gaps": [], "contradictions": [], "red_flags": [], "provenance": []},
        "patient_view": {"concerns": [], "questions_and_goals": [], "patient_reported_measurements_and_results": [],
                         "ai_suggestions_and_researched_conditions": []},
        "timeline": [], "facts": [],
    }}
    repo.update_intake(legacy_owner, session_id, lambda _: (SessionState.RENDERED, saved))
    session = f"/api/intake/{session_id}"
    with TestClient(create_app(test_repository=repo, test_identities=IDENTITIES)) as client:
        client.cookies.set("uptake_owner", "wrong-cookie")
        patient = bearer("demo-patient")
        assert client.post(f"{session}/claim", headers=patient).status_code == 204
        assert client.get(f"{session}/outputs", headers=patient).status_code == 404
        client.cookies.set("uptake_owner", "old-cookie")
        assert client.get(f"{session}/outputs").status_code == 401
        assert client.post(f"{session}/claim").status_code == 401
        assert client.get(f"{session}/outputs", headers=patient).status_code == 404
        assert client.post(f"{session}/claim", headers=patient).status_code == 204
        assert client.post(f"{session}/claim", headers=bearer("demo-stranger")).status_code == 204
        assert client.get(f"{session}/outputs", headers=bearer("demo-stranger")).status_code == 404
        assert client.get(f"{session}/outputs", headers=patient).status_code == 200
        assert client.get(f"{session}/approval", headers=patient).json() == {"approved_at": None}
        assert repo.intake_data(PATIENT.id, session_id, "intake") == saved
