"""Turn native portal input into citable patient messages."""

from datetime import datetime

from ..models import Role, Source, SourceMessage


def portal_message(chat_id: str, message_id: str, text: str, timestamp: datetime) -> SourceMessage:
    return SourceMessage(
        id=message_id, source=Source.UPTAKE, chat_id=chat_id, chat_title="Uptake portal",
        role=Role.USER, timestamp=timestamp, text=text,
    )
