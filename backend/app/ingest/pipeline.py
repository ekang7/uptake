"""Ingest steps (SPEC §3[A]-[C]): parse, relevance, screen, extract, reconcile. No persistence.

Agents are looked up at call time, so each can be replaced or stubbed on its own.
"""

from datetime import UTC, date, datetime
from importlib import import_module

from app.models import (
    ClinicalFact, Contradiction, ConversationInfo, ExtractorIn, ReconcilerIn, RedFlagResult,
    RelevanceIn, SafetyIn, SourceMessage,
)


class InvalidInput(ValueError):
    """The client sent something unusable (422). Other ValueErrors are server faults."""


def module(name: str):
    return import_module(f"app.{name}")


def parse(source: str, data: bytes | None, text: str | None, day: date | None) -> list[SourceMessage]:
    """Raises InvalidInput on input that is empty or not the stated format."""
    try:
        if source == "paste":
            messages = module("ingest.paste").parse(text or "", day)
        else:
            messages = module(f"ingest.{source}").parse(data or b"")
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise InvalidInput(f"malformed {source} export") from e
    if not messages:
        raise InvalidInput("no messages found")
    return messages


def by_chat(messages: list[SourceMessage]) -> list[list[SourceMessage]]:
    """One list per conversation, oldest conversation first, undated last."""
    chats: dict[str, list[SourceMessage]] = {}
    for m in messages:
        chats.setdefault(m.chat_id, []).append(m)
    latest = datetime.max.replace(tzinfo=UTC)
    return sorted(
        chats.values(),
        key=lambda c: min((m.timestamp for m in c if m.timestamp), default=latest),
    )


def classify(messages: list[SourceMessage]) -> list[ConversationInfo]:
    """The health-relevance pre-filter; relevant chats start selected."""
    classifier = module("classifiers.relevance").LLMRelevanceClassifier()
    out = []
    for chat in by_chat(messages):
        first = chat[0]
        relevant = classifier.classify(
            RelevanceIn(chat_id=first.chat_id, chat_title=first.chat_title, messages=chat)
        ).health_relevant
        times = [m.timestamp for m in chat if m.timestamp]
        out.append(ConversationInfo(
            chat_id=first.chat_id, chat_title=first.chat_title, source=first.source,
            health_relevant=relevant, selected=relevant, message_count=len(chat),
            first_at=min(times, default=None), last_at=max(times, default=None),
        ))
    return out


def screen(messages: list[SourceMessage]) -> list[RedFlagResult]:
    """Flags only. Stops at the first emergency, so a later failure cannot lose it."""
    run_safety = module("agents.safety").run_safety
    now = datetime.now(UTC)
    flags = []
    for m in messages:
        result = run_safety(SafetyIn(message=m, reference_time=now))
        if result.flag_class != "none":
            flags.append(result)
        if result.flag_class == "emergency":
            break
    return flags


def extract(
    messages: list[SourceMessage], facts: list[ClinicalFact]
) -> tuple[list[ClinicalFact], list[Contradiction]]:
    """Extract from `messages` conversation by conversation, then reconcile with `facts`."""
    run_extractor = module("agents.extractor").run_extractor
    facts = list(facts)
    for chat in by_chat(messages):
        facts += run_extractor(ExtractorIn(messages=chat, existing_facts=facts)).facts
    if not facts:
        return [], []
    out = module("agents.reconciler").run_reconciler(ReconcilerIn(facts=facts))
    return out.facts, out.contradictions
