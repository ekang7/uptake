"""Verify intake identities through the configured Supabase Auth project."""

from dataclasses import dataclass
from uuid import UUID

import httpx2 as httpx
from fastapi import HTTPException

from .config import Settings

AUTH_COOKIE = "uptake_access"


@dataclass(frozen=True)
class Identity:
    id: str
    provider: bool = False


def unauthorized() -> HTTPException:
    return HTTPException(401, "Sign in to access intake.", headers={
        "WWW-Authenticate": "Bearer", "Cache-Control": "no-store",
    })


def auth_request(settings: Settings, method: str, path: str, **options) -> dict:
    if not settings.supabase_url or not settings.supabase_publishable_key:
        raise HTTPException(503, "Sign-in is temporarily unavailable.")
    headers = {"apikey": settings.supabase_publishable_key, **options.pop("headers", {})}
    try:
        origin = httpx.URL(settings.supabase_url)
        if origin.scheme != "https" or not origin.host or origin.userinfo:
            raise ValueError("Supabase Auth requires an HTTPS URL")
        response = httpx.request(
            method, f"{settings.supabase_url.rstrip('/')}/auth/v1/{path}",
            headers=headers, timeout=5, **options,
        )
        if response.status_code in {400, 401, 403, 422}:
            raise unauthorized()
        if response.status_code == 429:
            raise HTTPException(429, "Too many authentication requests.")
        response.raise_for_status()
        data = response.json()
        if isinstance(data, dict):
            return data
    except (httpx.HTTPError, ValueError):
        pass
    raise HTTPException(503, "Sign-in is temporarily unavailable.")


def verify_identity(settings: Settings, token: str) -> Identity:
    data = auth_request(settings, "GET", "user", headers={"Authorization": f"Bearer {token}"})
    if data.get("role") != "authenticated" or data.get("is_anonymous") is True:
        raise unauthorized()
    try:
        user_id = str(UUID(data["id"]))
    except (KeyError, TypeError, ValueError, AttributeError):
        raise unauthorized() from None
    metadata = data.get("app_metadata")
    return Identity(user_id, isinstance(metadata, dict) and metadata.get("uptake_role") == "provider")
