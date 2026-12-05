"""Export parsers (SPEC §3[A]): each returns the active-branch SourceMessage list for its source."""

from typing import Literal

from app.ingest import chatgpt, claude


def detect(data: bytes) -> Literal["chatgpt", "claude"]:
    for source, mod in (("chatgpt", chatgpt), ("claude", claude)):
        try:
            mod.conversations(data)
            return source
        except ValueError:
            pass
    raise ValueError("unrecognized export: expected a ChatGPT or Claude conversations.json")
