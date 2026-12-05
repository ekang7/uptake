from app.ingest.common import export_conversations, message, required, unique
from app.models import Role, Source, SourceMessage


def parse_chatgpt(data: bytes) -> list[SourceMessage]:
    output = []
    for conversation in export_conversations(data, zipped=True):
        mapping = required(conversation, "mapping")
        if not isinstance(mapping, dict):
            raise ValueError("unsupported format: expected mapping object")
        current = required(conversation, "current_node")
        if not isinstance(current, str) or not current:
            raise ValueError("unsupported format: invalid current_node")
        chain = []
        seen = set()
        while current is not None:
            if not isinstance(current, str) or current in seen or current not in mapping:
                raise ValueError("unsupported format: invalid selected branch")
            seen.add(current)
            node = mapping[current]
            if not isinstance(node, dict):
                raise ValueError("unsupported format: invalid mapping node")
            chain.append(node)
            current = required(node, "parent")

        for node in reversed(chain):
            metadata = node.get("metadata")
            if isinstance(metadata, dict) and metadata.get("is_visually_hidden_from_conversation") is True:
                continue
            item = node.get("message")
            if item is None:
                continue
            if not isinstance(item, dict) or not isinstance(item.get("author"), dict):
                raise ValueError("unsupported format: invalid message object")
            author = required(item["author"], "role")
            if author not in ("user", "assistant"):
                continue
            content = required(item, "content")
            if isinstance(content, dict) and content.get("content_type") in (
                    "thoughts", "user_editable_context", "model_editable_context"):
                continue
            text = message_text(content)
            if text.strip():
                output.append(message(ident=required(item, "id"), source=Source.CHATGPT,
                                      chat_id=required(conversation, "id"),
                                      title=conversation.get("title"), role=Role(author),
                                      when=item.get("create_time"), text=text))
    return unique(output)


def message_text(content: object) -> str:
    if isinstance(content, dict):
        if "parts" in content:
            if not isinstance(content["parts"], list):
                raise ValueError("unsupported format: invalid message parts")
            parts = []
            for part in content["parts"]:
                if isinstance(part, str):
                    parts.append(part)
                elif isinstance(part, dict) and isinstance(part.get("text"), str):
                    parts.append(part["text"])
                elif not isinstance(part, dict) or part.get("content_type") != "image_asset_pointer":
                    raise ValueError("unsupported format: invalid message part")
            if any(part.strip() for part in parts) or "text" not in content:
                return "\n".join(parts)
        if isinstance(content.get("text"), str):
            return content["text"]
    raise ValueError("unsupported format: invalid message content")
