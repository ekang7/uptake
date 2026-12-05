from typing import Any

from app.ingest.common import export_conversations, message, required, unique
from app.models import Role, Source, SourceMessage

NON_TEXT_BLOCKS = ("thinking", "tool_use", "tool_result", "image", "document")


def parse_claude(data: bytes | dict[str, Any]) -> list[SourceMessage]:
    conversations = export_conversations(data, zipped=data.startswith(b"PK")) if isinstance(data, bytes) else [data]
    return unique([item for conversation in conversations for item in parse_conversation(conversation)])


def parse_conversation(conversation: dict[str, Any]) -> list[SourceMessage]:
    if not isinstance(conversation, dict):
        raise ValueError("unsupported format: expected conversation object")
    chat_id = required(conversation, "uuid")
    messages = required(conversation, "chat_messages")
    if not isinstance(messages, list):
        raise ValueError("unsupported format: expected chat_messages list")
    output = []
    for item in messages:
        if not isinstance(item, dict):
            raise ValueError("unsupported format: invalid message object")
        sender = required(item, "sender")
        if sender not in ("human", "assistant"):
            continue
        text = message_text(item)
        if text.strip():
            output.append(message(ident=required(item, "uuid"), source=Source.CLAUDE,
                                  chat_id=chat_id, title=conversation.get("name"),
                                  role=Role.USER if sender == "human" else Role.ASSISTANT,
                                  when=item.get("created_at"), text=text))
    return output


def message_text(item: dict[str, Any]) -> str:
    content = item.get("content")
    if isinstance(content, str) and content.strip():
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if not isinstance(block, dict):
                raise ValueError("unsupported format: invalid message block")
            if block.get("type") == "text" and isinstance(block.get("text"), str):
                parts.append(block["text"])
            elif block.get("type") not in NON_TEXT_BLOCKS:
                raise ValueError("unsupported format: invalid message block")
        text = "\n".join(parts)
        if text.strip():
            return text
    if isinstance(item.get("text"), str):
        return item["text"]
    if isinstance(content, (str, list)):
        return ""
    raise ValueError("unsupported format: invalid message content")
