"""Health-relevance pre-filter (SPEC §3[A]). Not an agent; implementations are swappable."""

from typing import Protocol

from app import llm
from app.models import RelevanceIn, RelevanceOut

# shortcut: health talk that starts after this many chars is missed; sample later text if it happens.
MAX_CHARS = 4000


class RelevanceClassifier(Protocol):
    def classify(self, conversation: RelevanceIn) -> RelevanceOut: ...


def _head(conversation: RelevanceIn) -> RelevanceIn:
    """The leading messages holding at most MAX_CHARS of text; the last one may be cut."""
    messages, left = [], MAX_CHARS
    for m in conversation.messages:
        if left <= 0:
            break
        messages.append(m.model_copy(update={"text": m.text[:left]}))
        left -= len(m.text)
    return conversation.model_copy(update={"messages": messages})


class LLMRelevanceClassifier:
    def classify(self, conversation: RelevanceIn) -> RelevanceOut:
        return llm.complete("relevance_classifier", _head(conversation), RelevanceOut)
