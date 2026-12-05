from fastapi.testclient import TestClient

from app.agents.safety import PHYSICAL_ESCALATION
from app.intake_form import load_intake_form
from intake_demo import RECORDINGS, app

QUOTE = "The simulated itch reached 4 out of 10."
HISTORY = "subjective.presenting_concern.history_of_present_illness"
UPLOAD = {"content-type": "application/octet-stream"}


def upload(client: TestClient) -> str:
    response = client.post("/api/intake", content=(RECORDINGS / "conversations.json").read_bytes(), headers=UPLOAD)
    assert response.status_code == 201
    assert "HttpOnly" in response.headers["set-cookie"]
    assert [(chat["chat_id"], chat["relevant"]) for chat in response.json()["conversations"]] == [
        ("itch", True), ("urgent", True), ("recipe", False),
    ]
    return f"/api/intake/{response.json()['session_id']}"


def test_recorded_intake_selection_and_exports():
    with TestClient(app) as client, TestClient(app) as stranger:
        session = upload(client)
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
        assert client.post(f"{session}/approval").json()["approved_at"]
        assert client.get(f"{session}/outputs").json() == output
        assert client.get(f"{session}/exports/json").json() == output
        assert client.get(f"{session}/exports/pdf").content == pdf.content


def test_recorded_escalation_stops_intake():
    with TestClient(app) as client:
        session = upload(client)
        response = client.post(f"{session}/outputs", json={"chat_ids": ["itch", "urgent"]})
        assert response.status_code == 200
        assert response.json()["escalation"] == [PHYSICAL_ESCALATION]
        assert response.json()["red_flags"][0]["status"] == "escalated"
        assert "summary" not in response.json()
        assert client.get(f"{session}/exports/pdf").status_code == 404
        assert client.post(f"{session}/approval").status_code == 409


def test_paste_and_bounded_inputs():
    with TestClient(app) as client:
        response = client.post("/api/intake", json={"text": QUOTE, "date": "2026-01-02"})
        assert response.status_code == 201
        assert response.json()["conversations"][0]["relevant"] is True
        response = client.post("/api/intake", json={"text": " "})
        assert response.status_code == 400
        assert response.json() == {"detail": "Invalid conversation input."}
        assert client.post("/api/intake", content=b"x" * (8 * 1024 * 1024 + 1), headers=UPLOAD).status_code == 413
