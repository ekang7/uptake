import json
from datetime import datetime

from app.models import SourceMessage

ROLES = {"human": "user", "assistant": "assistant"}


def conversations(data: bytes) -> list[dict]:
    convs = json.loads(data)
    if not isinstance(convs, list) or not all(isinstance(c, dict) and "chat_messages" in c for c in convs):
        raise ValueError("not a Claude export: expected chat_messages per conversation")
    return convs


def parse(data: bytes) -> list[SourceMessage]:
    out = []
    for c in conversations(data):
        for m in c["chat_messages"]:
            role = ROLES.get(m["sender"])
            if role is None or not m["text"].strip():
                continue
            out.append(SourceMessage(
                id=m["uuid"],
                source="claude",
                chat_id=c["uuid"],
                chat_title=c.get("name") or "",
                role=role,
                timestamp=datetime.fromisoformat(m["created_at"]),
                text=m["text"],
            ))
    return out
