"""Single shared bearer token, plus the audit trail for reads of session outputs."""

import hmac
import uuid
from datetime import UTC, datetime

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from app.db import Repo

_bearer = HTTPBearer(auto_error=False)


class AuditEntry(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    session_id: str
    user: str
    action: str
    at: datetime = Field(default_factory=lambda: datetime.now(UTC))


def _settings():
    from app.config import Settings

    return Settings()


def require_user(credentials: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> str:
    token = getattr(_settings(), "api_token", "")
    # An unset token rejects everyone.
    if not (
        token
        and credentials
        and hmac.compare_digest(credentials.credentials.encode(), token.encode())
    ):
        raise HTTPException(401, "invalid token", headers={"WWW-Authenticate": "Bearer"})
    return "api"


def audit(repo: Repo, user: str, action: str, session_id: str) -> None:
    repo.add("audit_log", AuditEntry(user=user, action=action, session_id=session_id))
