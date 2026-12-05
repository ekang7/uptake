import httpx2 as httpx
import pytest
from fastapi.testclient import TestClient

from app import auth
from app.api import create_app
from app.config import Settings
from app.db import MemoryDatabase
from intake_demo import IDENTITIES, PATIENT, bearer

BROWSER = {"X-Uptake-Request": "1"}


def test_every_intake_route_requires_authentication():
    app = create_app(test_repository=MemoryDatabase(), test_identities=IDENTITIES)
    with TestClient(app) as client:
        session = "/api/intake/test"
        paths = [
            ("POST", "/api/intake"), ("POST", f"{session}/claim"),
            ("GET", f"{session}/outputs"), ("POST", f"{session}/outputs"),
            ("GET", f"{session}/approval"), ("POST", f"{session}/approval"),
            ("GET", f"{session}/state"), ("POST", f"{session}/state"),
            ("POST", f"{session}/answers"), ("GET", f"{session}/exports/pdf"),
            ("GET", f"{session}/exports/json"),
        ]
        for method, path in paths:
            for headers in ({}, bearer("invalid")):
                response = client.request(method, path, headers=headers)
                assert response.status_code == 401, (method, path)
                assert response.headers["www-authenticate"] == "Bearer"
        assert client.get("/health").status_code == 200


def test_supabase_sign_in_and_server_verified_roles(monkeypatch):
    settings = Settings(_env_file=None, supabase_url="https://offline.example", supabase_publishable_key="test")
    verified = {
        "id": PATIENT.id, "role": "authenticated", "app_metadata": {},
        "user_metadata": {"uptake_role": "provider"},
    }

    def upstream(method, url, *, headers, timeout, **options):
        assert headers["apikey"] == "test"
        assert timeout == 5
        request = httpx.Request(method, url)
        if method == "POST":
            assert url == "https://offline.example/auth/v1/token?grant_type=password"
            assert options["json"] == {"email": "user@example.org", "password": "synthetic"}
            return httpx.Response(200, json={"access_token": "valid-token", "expires_in": 1800}, request=request)
        assert url == "https://offline.example/auth/v1/user"
        if headers.get("Authorization") == "Bearer valid-token":
            return httpx.Response(200, json=verified, request=request)
        return httpx.Response(401, request=request)

    monkeypatch.setattr(auth.httpx, "request", upstream)
    with TestClient(create_app(settings=settings, test_repository=MemoryDatabase()), base_url="https://testserver") as client:
        login = {"email": "user@example.org", "password": "synthetic"}
        assert client.post("/api/auth/sign-in", json=login).status_code == 403
        response = client.post("/api/auth/sign-in", json=login, headers=BROWSER)
        assert response.status_code == 204
        assert not response.content
        cookie = response.headers["set-cookie"]
        assert all(option in cookie for option in ("HttpOnly", "Secure", "SameSite=strict", "Max-Age=1800"))
        assert client.get("/api/auth/me").json() == {"provider": False}
        assert client.get("/api/auth/me", headers=bearer("unsigned.data")).status_code == 401
        assert client.get("/api/auth/me", headers=bearer("demo-patient")).status_code == 401
        assert client.get("/api/auth/me", headers={"Authorization": "Basic valid-token"}).status_code == 401

        verified["app_metadata"]["uptake_role"] = "provider"
        assert client.get("/api/auth/me").json() == {"provider": True}
        assert client.post("/api/intake/test/approval").status_code == 403
        assert client.post("/api/intake/test/approval", headers=BROWSER).status_code == 404
        verified["is_anonymous"] = True
        assert client.get("/api/auth/me").status_code == 401
        assert client.post("/api/auth/sign-out", headers=BROWSER).status_code == 204
        assert "uptake_access" not in client.cookies


def test_synthetic_identities_require_an_in_memory_app():
    with pytest.raises(ValueError, match="in-memory"):
        create_app(test_identities=IDENTITIES)
