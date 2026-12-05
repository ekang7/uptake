import re
from datetime import UTC, date, datetime, time

from app.models import SourceMessage, paste_message_id

# "User:" / "Assistant:" at line start mark turns; text with no label is one user message.
TURN = re.compile(r"^(User|Assistant):[ \t]?", re.MULTILINE)


def parse(text: str, date: date | None = None) -> list[SourceMessage]:
    ts = datetime.combine(date, time(), UTC) if date else None
    parts = TURN.split(text)
    turns = [("user", parts[0])] + [
        (label.lower(), body) for label, body in zip(parts[1::2], parts[2::2])
    ]
    kept = [(role, body) for role, body in turns if body.strip()]
    chat_id = paste_message_id(text, -1)  # one chat per paste
    return [
        SourceMessage(
            id=paste_message_id(text, i),
            source="paste",
            chat_id=chat_id,
            chat_title="Pasted text",
            role=role,
            timestamp=ts,
            text=body,
        )
        for i, (role, body) in enumerate(kept)
    ]
