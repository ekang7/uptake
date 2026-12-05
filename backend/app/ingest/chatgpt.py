import io
import json
import zipfile
from datetime import UTC, datetime

from app.models import SourceMessage

ROLES = ("user", "assistant")


def conversations(data: bytes) -> list[dict]:
    """Accepts the export zip or its conversations.json; raises ValueError on any other shape."""
    if data[:2] == b"PK":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                name = next((n for n in z.namelist() if n.endswith("conversations.json")), None)
                if name is None:
                    raise ValueError("zip has no conversations.json")
                data = z.read(name)
        except zipfile.BadZipFile as e:
            raise ValueError("bad zip") from e
    convs = json.loads(data)
    if not isinstance(convs, list) or not all(
        isinstance(c, dict) and "mapping" in c and "current_node" in c for c in convs
    ):
        raise ValueError("not a ChatGPT export: expected mapping/current_node per conversation")
    return convs


def parse(data: bytes) -> list[SourceMessage]:
    out = []
    for c in conversations(data):
        # Walk up from current_node: edited and regenerated branches are not on this path.
        path, nid = [], c["current_node"]
        while nid:
            path.append(nid)
            nid = c["mapping"][nid]["parent"]
        for nid in reversed(path):
            m = c["mapping"][nid]["message"]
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
