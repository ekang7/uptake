import json
from datetime import datetime

from app.models import SourceMessage

ROLES = {"human": "user", "assistant": "assistant"}


def validate(obj) -> list[dict]:
    if not isinstance(obj, list):
        raise TypeError("not a Claude export: expected a list of conversations")
    for c in obj:
        if not (isinstance(c, dict) and isinstance(c.get("uuid"), str)
                and isinstance(c.get("chat_messages"), list)
                and (c.get("name") is None or isinstance(c["name"], str))):
            raise TypeError("not a Claude export: needs uuid and chat_messages per conversation")
        for m in c["chat_messages"]:
            if not (isinstance(m, dict) and isinstance(m.get("uuid"), str)
                    and isinstance(m.get("sender"), str) and isinstance(m.get("text"), str)
                    and isinstance(m.get("created_at"), str)):
                raise TypeError("Claude message is malformed")
    return obj


def parse(data: bytes) -> list[SourceMessage]:
    out = []
    for c in validate(json.loads(data)):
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
