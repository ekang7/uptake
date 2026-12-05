import json
from datetime import UTC, datetime
from io import BytesIO
from lzma import LZMAError
from typing import Any
from zipfile import BadZipFile, ZipFile
from zlib import error as ZlibError

from pydantic import ValidationError

from app.models import Role, Source, SourceMessage


MAX_ARCHIVE_BYTES = 20 * 1024 * 1024
MAX_JSON_BYTES = 50 * 1024 * 1024
EXPORT_ENTRY = "conversations.json"


def export_conversations(data: bytes, *, zipped: bool) -> list[dict[str, Any]]:
    if zipped:
        if len(data) > MAX_ARCHIVE_BYTES:
            raise ValueError("archive exceeds size limit")
        try:
            with ZipFile(BytesIO(data)) as archive:
                entries = [item for item in archive.infolist() if item.filename == EXPORT_ENTRY]
                if len(entries) != 1 or entries[0].file_size > MAX_JSON_BYTES:
                    raise ValueError("archive must contain one bounded conversations.json")
                with archive.open(entries[0]) as entry:
                    data = entry.read(MAX_JSON_BYTES + 1)
        except (BadZipFile, RuntimeError, OSError, EOFError, LZMAError, ZlibError):
            raise ValueError("invalid zip archive") from None
    if len(data) > MAX_JSON_BYTES:
        raise ValueError("JSON exceeds size limit")
    try:
        conversations = json.loads(data)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ValueError("invalid conversations.json") from None
    if not isinstance(conversations, list) or any(not isinstance(item, dict) for item in conversations):
        raise ValueError("unsupported format: expected conversation list")
    return conversations


def timestamp(value: Any) -> datetime | None:
    if value is None:
        return None
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return datetime.fromtimestamp(value, UTC)
        if isinstance(value, str):
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed
    except (ValueError, OverflowError, OSError):
        pass
    raise ValueError("invalid timestamp")


def message(*, ident: str, source: Source, chat_id: str, title: str | None, role: Role,
            when: Any, text: str) -> SourceMessage:
    created_at = when if isinstance(when, datetime) else timestamp(when)
    try:
        return SourceMessage(id=ident, source=source, chat_id=chat_id,
                             chat_title="" if title is None else title,
                             role=role, timestamp=created_at, text=text)
    except ValidationError:
        raise ValueError("unsupported format: invalid source message fields") from None


def required(obj: dict[str, Any], key: str) -> Any:
    if key not in obj:
        raise ValueError(f"unsupported format: missing {key}")
    return obj[key]


def unique(messages: list[SourceMessage]) -> list[SourceMessage]:
    ids = [item.id for item in messages]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate message identity in input")
    return messages
