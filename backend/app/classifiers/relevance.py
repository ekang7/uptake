"""Conversation-level health relevance for patient review."""

from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, StrictBool

from .. import llm
from ..config import Settings
from ..models import Role, SourceMessage


class RelevanceClassifier(Protocol):
    def classify(self, messages: Sequence[SourceMessage]) -> bool: ...


class RelevanceMessage(BaseModel):
    role: Role
    text: str


class RelevanceInput(BaseModel):
    title: str
    messages: list[RelevanceMessage]


class RelevanceOutput(BaseModel):
    relevant: StrictBool


class LLMRelevanceClassifier:
    def __init__(
        self,
        *,
        settings: Settings | None = None,
        replay: Path | None = None,
        budget: llm.Budget | None = None,
        record: Path | None = None,
    ) -> None:
        self.settings = settings
        self.replay = replay
        self.budget = budget
        self.record = record

    def classify(self, messages: Sequence[SourceMessage]) -> bool:
        if not messages:
            raise ValueError("Expected messages from one conversation")
        first = messages[0]
        if any((message.source, message.chat_id) != (first.source, first.chat_id) for message in messages):
            raise ValueError("Expected messages from one conversation")

        conversation = RelevanceInput(
            title=first.chat_title,
            messages=[RelevanceMessage(role=message.role, text=message.text) for message in messages],
        )
        return llm.complete(
            "classifier",
            conversation,
            RelevanceOutput,
            settings=self.settings,
            replay=self.replay,
            budget=self.budget,
            record=self.record,
            synthetic=self.record is not None,
        ).relevant
