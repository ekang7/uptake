"""Replay a synthetic export and its matched control and compare all first-round facts and questions."""

import argparse
import json
import re
from datetime import datetime
from pathlib import Path
from typing import get_args

from .agents.completeness import CompletenessInput, run_completeness
from .agents.question_gen import QuestionInput, ResearchReplay, ResearchTopic, run_question_generation
from .ingest.chatgpt import parse_chatgpt
from .ingest.claude import parse_claude
from .llm import CompletionError
from .models import SourceMessage
from .pipeline import process_selection, review_conversations
from .validators.evidence import validate_facts


def read_export(path: Path) -> list[SourceMessage]:
    data = path.read_bytes()
    return parse_chatgpt(data) if data.startswith(b"PK") else parse_claude(data)


def replay_side(messages, changed, replay, screened_at, research):
    review = review_conversations(messages, replay=replay)
    selected = [chat.identity for chat in review if chat.relevant]
    processed = process_selection(review, selected, screened_at=screened_at, replay=replay)
    extracted, reconciled = processed.extraction, processed.reconciliation
    if changed not in {message.id for message in processed.messages}:
        raise ValueError("The changed message was excluded from the clinical pipeline")
    if not extracted or not extracted.facts or not reconciled or not reconciled.facts:
        raise ValueError("The replay produced no clinical facts")
    if validate_facts(extracted.raw_records, processed.messages)[1]:
        raise ValueError("The replay produced an ungrounded fact candidate")

    gaps = run_completeness(CompletenessInput(
        facts=reconciled.facts, contradictions=reconciled.contradictions, transcript=processed.messages,
    ), replay=replay)
    concerns = [fact.name for fact in reconciled.facts if fact.category in {"symptom", "condition"}
                and fact.subject == "self" and fact.asserted_by == "patient" and not fact.negated]
    topic = next((term for concern in concerns for term in get_args(ResearchTopic)
                  if re.search(rf"\b{re.escape(term)}\b", concern, re.IGNORECASE)), None) if research else None
    questions = run_question_generation(QuestionInput(
        gaps=gaps, facts=reconciled.facts, messages=processed.messages,
        chief_complaint=next(iter(concerns), ""), research_topic=topic,
    ), replay=replay, research_replay=research)
    if questions.rejected_count or not questions.questions:
        raise ValueError("The replay produced rejected or empty questions")

    positions = {fact.id: index for index, fact in enumerate(reconciled.facts)}
    original_positions = {fact.id: index for index, fact in enumerate(extracted.facts)}
    return {
        "selection": [item.model_dump() for item in selected],
        "extracted_facts": [fact.model_dump(exclude={"id"}) for fact in extracted.facts],
        "active_facts": [fact.model_dump(exclude={"id"}) for fact in reconciled.facts],
        "superseded_by": sorted((original_positions[old], positions[new]) for old, new in reconciled.superseded_by.items()),
        "contradictions": [(positions[left], positions[right]) for left, right in reconciled.contradictions],
        "questions": [question.model_dump(exclude={"id"}) for question in questions.questions],
    }


def compare_pair(original: Path, control: Path, *, replay: Path, screened_at: datetime,
                 research: ResearchReplay | None = None) -> dict[str, int]:
    if screened_at.utcoffset() is None or not replay.is_dir():
        raise ValueError("A timezone-aware screening time and a provider replay directory are required")
    first, second = read_export(original), read_export(control)
    changed = []
    for left, right in zip(first, second, strict=True):
        if left.model_dump(exclude={"text"}) != right.model_dump(exclude={"text"}):
            raise ValueError("Matched exports must preserve source identity, role, and timestamp")
        if left.text != right.text:
            changed.append(left.id)
    if len(changed) != 1:
        raise ValueError("Matched exports must differ in exactly one message")
    before, after = (replay_side(messages, changed[0], replay, screened_at, research) for messages in (first, second))
    for name in before:
        if before[name] != after[name]:
            raise ValueError(f"Matched exports differ in {name}")
    return {name: len(records) for name, records in before.items()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path)
    parser.add_argument("control", type=Path)
    parser.add_argument("--replay", type=Path, required=True)
    parser.add_argument("--screened-at", type=datetime.fromisoformat, required=True)
    parser.add_argument("--research-replay", type=Path, help="Frozen search, page and clinical-table responses")
    args = parser.parse_args()
    try:
        research = ResearchReplay.model_validate_json(args.research_replay.read_bytes()) if args.research_replay else None
        print(json.dumps(compare_pair(args.original, args.control, replay=args.replay,
                                      screened_at=args.screened_at, research=research)))
    except (CompletionError, OSError, ValueError) as error:
        parser.exit(1, f"Pair evaluation failed: {error}\n")
