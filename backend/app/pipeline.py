"""Review imported conversations and process only the patient's selection."""

from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

from .agents.extractor import ExtractionInput, ExtractionResult, run_extraction
from .agents.reconciler import ReconciliationInput, ReconciliationResult, run_reconciliation
from .agents.safety import escalation_messages, run_safety
from .classifiers.relevance import LLMRelevanceClassifier, RelevanceClassifier
from .config import Settings
from .llm import Budget
from .models import Contract, SafetyResult, SafetyStatus, SessionState, Source, SourceMessage


class ConversationId(Contract):
    model_config = {"frozen": True}

    source: Source
    chat_id: str


class ReviewedConversation(Contract):
    identity: ConversationId
    title: str
    relevant: bool
    messages: list[SourceMessage]


class ProcessedSelection(Contract):
    state: SessionState
    messages: list[SourceMessage]
    safety: SafetyResult
    escalation: list[str]
    extraction: ExtractionResult | None = None
    reconciliation: ReconciliationResult | None = None


def review_conversations(
    messages: Iterable[SourceMessage],
    *,
    classifier: RelevanceClassifier | None = None,
    settings: Settings | None = None,
    replay: Path | None = None,
    budget: Budget | None = None,
    record: Path | None = None,
) -> list[ReviewedConversation]:
    if classifier is None:
        classifier = LLMRelevanceClassifier(settings=settings, replay=replay, budget=budget, record=record)
    conversations: dict[ConversationId, list[SourceMessage]] = {}
    for message in messages:
        identity = ConversationId(source=message.source, chat_id=message.chat_id)
        conversations.setdefault(identity, []).append(message)

    for chat in conversations.values():
        if all(message.timestamp is not None for message in chat):
            chat.sort(key=lambda message: message.timestamp)

    return [
        ReviewedConversation(
            identity=identity, title=chat[0].chat_title, relevant=classifier.classify(chat), messages=chat,
        )
        for identity, chat in conversations.items()
    ]


def process_selection(
    review: Iterable[ReviewedConversation],
    selected: Iterable[ConversationId],
    *,
    screened_at: datetime | None = None,
    settings: Settings | None = None,
    replay: Path | None = None,
    budget: Budget | None = None,
    record: Path | None = None,
) -> ProcessedSelection:
    """Use the server-held review and retain exact source messages with the result."""
    identities = set(selected)
    chats = [chat for chat in review if chat.identity in identities]
    if {chat.identity for chat in chats} != identities or any(not chat.relevant for chat in chats):
        raise ValueError("Selection must contain only reviewed, relevant conversations")
    messages = [message for chat in chats for message in chat.messages]
    if len({message.id for message in messages}) != len(messages):
        raise ValueError("Selected messages must have unique IDs for storage and evidence")

    options = dict(settings=settings, replay=replay, budget=budget, record=record)
    safety = run_safety(messages, screened_at=screened_at, **options)
    result = ProcessedSelection(
        state=SessionState.ESCALATED if safety.status == SafetyStatus.ESCALATED else SessionState.SCREENED,
        messages=messages, safety=safety, escalation=escalation_messages(safety),
    )
    if result.state == SessionState.ESCALATED or not messages:
        return result

    extraction = run_extraction(ExtractionInput(messages=messages), synthetic=record is not None, **options)
    if replay is not None or record is not None:
        # Record and replay use matching fact IDs, unlike provider candidate records.
        extraction.facts = [
            fact.model_copy(update={"id": f"fact-{index}"}) for index, fact in enumerate(extraction.facts)
        ]
    reconciliation = run_reconciliation(ReconciliationInput(facts=extraction.facts), synthetic=record is not None, **options)
    return result.model_copy(update={
        "state": SessionState.EXTRACTED, "extraction": extraction, "reconciliation": reconciliation,
    })
