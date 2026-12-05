from datetime import UTC, datetime
from typing import Any

from app.models import Source, SourceMessage


def timestamp(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(value, UTC)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed
        except ValueError as exc:
            raise ValueError("invalid timestamp") from exc
    raise ValueError("invalid timestamp")


def message(*, ident: str, source: Source, chat_id: str, title: str, role: str,
            when: Any, text: str) -> SourceMessage:
    return SourceMessage(id=ident, source=source, chat_id=chat_id, chat_title=title,
                         role=role, timestamp=timestamp(when), text=text)


def required(obj: dict[str, Any], key: str) -> Any:
    if key not in obj:
        raise ValueError(f"unsupported format: missing {key}")
    return obj[key]


def unique(messages: list[SourceMessage]) -> list[SourceMessage]:
    ids = [item.id for item in messages]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate message identity in input")
    return messages
