import json
from io import BytesIO
from zipfile import BadZipFile, ZipFile

from app.models import Role, Source, SourceMessage
from app.ingest.common import message, required, unique

MAX_ARCHIVE_BYTES = 20 * 1024 * 1024
MAX_JSON_BYTES = 50 * 1024 * 1024


def parse_chatgpt(data: bytes) -> list[SourceMessage]:
    if len(data) > MAX_ARCHIVE_BYTES:
        raise ValueError("archive exceeds size limit")
    try:
        with ZipFile(BytesIO(data)) as archive:
            entries = [item for item in archive.infolist() if item.filename == "conversations.json"]
            if len(entries) != 1 or entries[0].file_size > MAX_JSON_BYTES:
                raise ValueError("archive must contain one bounded conversations.json")
            raw = archive.read(entries[0])
    except BadZipFile as exc:
        raise ValueError("invalid zip archive") from exc
    try:
        conversations = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("invalid conversations.json") from exc
    if not isinstance(conversations, list):
        raise ValueError("unsupported format: expected conversation list")
    output = []
    try:
        for conversation in conversations:
            mapping = required(conversation, "mapping")
            if not isinstance(mapping, dict):
                raise ValueError("unsupported format: expected mapping object")
            current = conversation.get("current_node")
            chain = []
            seen = set()
            while current:
                if current in seen or current not in mapping:
                    raise ValueError("unsupported format: invalid selected branch")
                seen.add(current)
                node = mapping[current]
                chain.append(node)
                current = node.get("parent")
            chain.reverse()
            for node in chain:
                if not isinstance(node, dict):
                    raise ValueError("unsupported format: invalid mapping node")
                item = node.get("message")
                if not item:
                    continue
                if not isinstance(item, dict):
                    raise ValueError("unsupported format: invalid message object")
                author = item.get("author", {}).get("role")
                if author not in {"user", "assistant"}:
                    continue
                content = item.get("content", {})
                if not isinstance(content, dict) or not isinstance(content.get("parts", []), list):
                    raise ValueError("unsupported format: invalid message content")
                parts = content.get("parts", [])
                text = "\n".join(part for part in parts if isinstance(part, str) and part.strip())
                if not text.strip():
                    continue
                output.append(message(ident=str(required(item, "id")), source=Source.CHATGPT,
                                      chat_id=str(required(conversation, "id")),
                                      title=conversation.get("title") or "", role=Role(author),
                                      when=item.get("create_time"), text=text))
    except (TypeError, KeyError, AttributeError) as exc:
        raise ValueError("unsupported ChatGPT conversation format") from exc
    return unique(output)
