"""Explicit offline ASGI entry point for the synthetic browser gate."""

from datetime import UTC, datetime
from pathlib import Path

from app.api import create_app
from app.auth import Identity
from app.db import MemoryDatabase

RECORDINGS = Path(__file__).parent / "recordings" / "intake"
PATIENT = Identity("00000000-0000-4000-8000-000000000001")
STRANGER = Identity("00000000-0000-4000-8000-000000000002")
PROVIDER = Identity("00000000-0000-4000-8000-000000000003", provider=True)
IDENTITIES = {"demo-patient": PATIENT, "demo-stranger": STRANGER, "demo-provider": PROVIDER}


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


class DemoDatabase(MemoryDatabase):
    def create_session(self, patient_id: str, session_id: str, *, review: list[dict] | None = None) -> None:
        super().create_session(patient_id, session_id, review=review)
        self.provider_access.add((session_id, PROVIDER.id))


app = create_app(
    test_repository=DemoDatabase(), test_identities=IDENTITIES,
    replay=RECORDINGS, screened_at=datetime(2026, 1, 2, tzinfo=UTC),
)
