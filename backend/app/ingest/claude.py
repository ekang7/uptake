from typing import Any

from app.ingest.common import message, required, unique
from app.models import Role, Source, SourceMessage


def parse_claude(conversation: dict[str, Any]) -> list[SourceMessage]:
    try:
        chat_id = str(required(conversation, "uuid"))
        chat_title = str(conversation.get("name") or "")
        messages = required(conversation, "chat_messages")
        if not isinstance(messages, list):
            raise ValueError("unsupported format: expected chat_messages list")
        output = []
        for item in messages:
            sender = item.get("sender")
            if sender not in {"human", "assistant"}:
                continue
            content = item.get("content")
            if isinstance(content, str):
                text = content
            elif isinstance(content, list):
                text = "\n".join(block["text"] for block in content
                                 if isinstance(block, dict) and block.get("type") == "text"
                                 and isinstance(block.get("text"), str) and block["text"].strip())
            else:
                raise ValueError("unsupported format: invalid message content")
            if text.strip():
                output.append(message(ident=str(required(item, "uuid")), source=Source.CLAUDE,
                                      chat_id=chat_id, title=chat_title,
                                      role=Role.USER if sender == "human" else Role.ASSISTANT,
                                      when=item.get("created_at"), text=text))
        return unique(output)
    except (TypeError, KeyError, AttributeError) as exc:
        raise ValueError("unsupported Claude conversation format") from exc
