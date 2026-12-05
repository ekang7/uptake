"""Export parsers (SPEC §3[A]): each returns the active-branch SourceMessage list for its source."""

from typing import Literal

from app.ingest import chatgpt, claude


def detect(data: bytes) -> Literal["chatgpt", "claude"]:
    obj = chatgpt.load(data)  # decoded once; both validators read the same object
    matches = []
    for source, mod in (("chatgpt", chatgpt), ("claude", claude)):
        try:
            mod.validate(obj)
        except (TypeError, ValueError):
            continue
        matches.append(source)
    if len(matches) != 1:
        raise ValueError(f"unrecognized export: {len(matches)} formats match, expected exactly 1")
    return matches[0]
