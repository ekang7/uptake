import io
import json
import zipfile
from datetime import UTC, datetime

from app.models import SourceMessage

ROLES = ("user", "assistant")
MAX_EXPORT_BYTES = 200 * 1024 * 1024  # decompressed conversations.json; the upload cap is on the zip


def _num_or_none(v) -> bool:
    return v is None or (isinstance(v, int | float) and not isinstance(v, bool))


def load(data: bytes):
    """Decoded conversations.json, from the export zip or the bare file."""
    try:
        if data[:2] == b"PK":
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                name = next((n for n in z.namelist() if n.endswith("conversations.json")), None)
                if name is None:
                    raise ValueError("zip has no conversations.json")
                with z.open(name) as f:
                    raw = f.read(MAX_EXPORT_BYTES + 1)  # bounded: the declared size can lie
            if len(raw) > MAX_EXPORT_BYTES:
                raise ValueError("conversations.json too large")
            data = raw
        return json.loads(data)
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError) as e:  # + encrypted, unsupported method
        raise ValueError("bad zip") from e


def validate(obj) -> list[dict]:
    if not isinstance(obj, list):
        raise TypeError("not a ChatGPT export: expected a list of conversations")
    for c in obj:
        if not (isinstance(c, dict) and isinstance(c.get("mapping"), dict)
                and isinstance(c.get("conversation_id"), str)
                and (c.get("current_node") is None or isinstance(c["current_node"], str))
                and (c.get("title") is None or isinstance(c["title"], str))):
            raise TypeError("not a ChatGPT export: needs mapping, conversation_id, current_node")
        for node in c["mapping"].values():
            if not isinstance(node, dict) or "parent" not in node:
                raise TypeError("ChatGPT node has no parent field")
            if node["parent"] is not None and not isinstance(node["parent"], str):
                raise TypeError("ChatGPT parent must be an id or null")
            m = node.get("message")
            if m is None:
                continue
            if not (isinstance(m, dict) and isinstance(m.get("author"), dict)
                    and isinstance(m["author"].get("role"), str) and isinstance(m.get("content"), dict)
                    and isinstance(m["content"].get("parts", []), list)
                    and _num_or_none(m.get("create_time"))):
                raise TypeError("ChatGPT message is malformed")
    return obj


def parse(data: bytes) -> list[SourceMessage]:
    out = []
    for c in validate(load(data)):
        # Walk up from current_node: edited and regenerated branches are not on this path.
        path, seen, nid = [], set(), c["current_node"]
        while nid:
            node = c["mapping"].get(nid)
            if node is None:
                raise ValueError(f"ChatGPT parent link to missing node {nid!r}")
            if nid in seen:
                raise ValueError("ChatGPT mapping has a cycle")
            seen.add(nid)
            path.append((nid, node["message"]))
            nid = node["parent"]
        for nid, m in reversed(path):
            if not m or m["author"]["role"] not in ROLES:
                continue
            text = "\n".join(p for p in m["content"].get("parts", []) if isinstance(p, str))
            if not text.strip():
                continue
            ts = m["create_time"]
            out.append(SourceMessage(
                id=nid,
                source="chatgpt",
                chat_id=c["conversation_id"],
                chat_title=c.get("title") or "",
                role=m["author"]["role"],
                timestamp=datetime.fromtimestamp(ts, UTC) if ts is not None else None,
                text=text,
            ))
    return out
