import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app import llm
from app.classifiers.relevance import MAX_CHARS, LLMRelevanceClassifier
from app.models import RelevanceIn, RelevanceOut, SourceMessage

PATIENTS = Path(__file__).resolve().parents[2] / "fixtures" / "patients"


def conversations(pid):
    """Minimal fixture loader until B2's parsers land."""

    def conversation(source, chat_id, title, rows):
        messages = [
            SourceMessage(id=i, source=source, chat_id=chat_id, chat_title=title,
                          role=role, timestamp=at, text=text)
            for i, role, at, text in rows
        ]
        return RelevanceIn(chat_id=chat_id, chat_title=title, messages=messages)

    def export(source):
        return json.loads((PATIENTS / pid / source / "conversations.json").read_text())

    for c in export("chatgpt"):
        rows, node_id = [], c["current_node"]
        while node_id:
            node = c["mapping"][node_id]
            m = node["message"]
            if m and m["author"]["role"] != "system":
                at = datetime.fromtimestamp(m["create_time"], UTC)
                rows.append((node_id, m["author"]["role"], at, m["content"]["parts"][0]))
            node_id = node["parent"]
        yield conversation("chatgpt", c["conversation_id"], c["title"], rows[::-1])
    for c in export("claude"):
        rows = [
            (m["uuid"], "user" if m["sender"] == "human" else "assistant", m["created_at"], m["text"])
            for m in c["chat_messages"]
        ]
        yield conversation("claude", c["uuid"], c["name"], rows)


@pytest.mark.parametrize("pid", [f"p{i:02}" for i in range(1, 11)])
def test_excludes_exactly_the_non_health_chats(pid):
    """Replays cassettes under `make test`; UPTAKE_LLM_MODE=record re-records them live."""
    labels = json.loads((PATIENTS / pid / "labels.json").read_text())
    chats = list(conversations(pid))
    classifier = LLMRelevanceClassifier()
    excluded = {c.chat_id for c in chats if not classifier.classify(c).health_relevant}
    print(f"{pid}: kept {len(chats) - len(excluded)}, excluded {len(excluded)}")
    assert excluded == set(labels["non_health_chat_ids"])


def test_sends_only_the_first_chars(monkeypatch):
    sent = []
    monkeypatch.setattr(llm, "complete", lambda agent, i, out: sent.append(i) or RelevanceOut(health_relevant=True))
    message = next(conversations("p01")).messages[0]
    long = [message.model_copy(update={"text": "x" * 3000}) for _ in range(3)]
    LLMRelevanceClassifier().classify(RelevanceIn(chat_id="c", chat_title="t", messages=long))
    assert [len(m.text) for m in sent[0].messages] == [3000, MAX_CHARS - 3000]
