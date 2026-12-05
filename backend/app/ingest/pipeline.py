"""Ingest steps (SPEC §3[A]-[C]): parse, relevance, screen, extract, reconcile. No persistence.

Agents are looked up at call time, so each can be replaced or stubbed on its own.
"""

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from importlib import import_module

from app.models import (
    ClinicalFact, Contradiction, ConversationInfo, ExtractorIn, ReconcilerIn, RedFlagResult,
    RelevanceIn, SafetyIn, SourceMessage,
)


log = logging.getLogger(__name__)
SCREEN_WORKERS = 8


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
    # Offset-free timestamps are read as UTC: mixed with offset-aware ones they cannot be sorted.
    return [
        m.model_copy(update={"timestamp": m.timestamp.replace(tzinfo=UTC)})
        if m.timestamp and m.timestamp.tzinfo is None else m
        for m in messages
    ]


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
    chats = by_chat(messages)

    def one(chat: list[SourceMessage]) -> bool:
        first = chat[0]
        return classifier.classify(
            RelevanceIn(chat_id=first.chat_id, chat_title=first.chat_title, messages=chat)
        ).health_relevant

    # Independent calls, so they run in parallel; results keep chat order.
    with ThreadPoolExecutor(max_workers=SCREEN_WORKERS) as pool:
        verdicts = list(pool.map(one, chats))
    out = []
    for chat, relevant in zip(chats, verdicts):
        first = chat[0]
        times = [m.timestamp for m in chat if m.timestamp]
        out.append(ConversationInfo(
            chat_id=first.chat_id, chat_title=first.chat_title, source=first.source,
            health_relevant=relevant, selected=relevant, message_count=len(chat),
            first_at=min(times, default=None), last_at=max(times, default=None),
        ))
    return out


def screen(messages: list[SourceMessage]) -> list[RedFlagResult]:
    """Flags only. Every message is screened. A failure propagates unless another message is an
    emergency: that must be saved, not lost to a retry."""
    run_safety = module("agents.safety").run_safety
    now = datetime.now(UTC)

    def one(m: SourceMessage) -> RedFlagResult | Exception:
        try:
            return run_safety(SafetyIn(message=m, reference_time=now))
        except Exception as e:  # noqa: BLE001 -- returned, then raised below unless an emergency
            return e

    # Independent calls, so they run in parallel; results keep message order.
    with ThreadPoolExecutor(max_workers=SCREEN_WORKERS) as pool:
        results = list(pool.map(one, messages))
    flags = [r for r in results if isinstance(r, RedFlagResult) and r.flag_class != "none"]
    failures = [r for r in results if isinstance(r, Exception)]
    if failures and not any(f.flag_class == "emergency" for f in flags):
        raise failures[0]
    for e in failures:
        log.warning("screen failed after an emergency: %s", type(e).__name__)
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
