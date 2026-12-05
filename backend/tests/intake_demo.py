"""Explicit offline ASGI entry point for the synthetic browser gate."""

from datetime import UTC, datetime
from pathlib import Path

from app.api import create_app
from app.db import MemoryDatabase

RECORDINGS = Path(__file__).parent / "recordings" / "intake"
app = create_app(
    test_repository=MemoryDatabase(), replay=RECORDINGS, screened_at=datetime(2026, 1, 2, tzinfo=UTC),
)
