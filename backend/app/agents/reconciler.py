"""Reconcile accepted facts using model-proposed references."""

from collections import Counter
from pathlib import Path
from uuid import uuid4

from pydantic import Field

from .. import llm
from ..config import Settings
from ..models import ClinicalFact, Contract, FactId


class ReconciliationInput(Contract):
    facts: list[ClinicalFact]


class ReconciliationMatches(Contract):
    duplicates: list[list[FactId]]
    contradictions: list[tuple[FactId, FactId]]


class ReconciliationResult(Contract):
    """Active facts and contradiction pairs, with links from original IDs to new facts."""

    facts: list[ClinicalFact]
    superseded_by: dict[FactId, FactId] = Field(default_factory=dict)
    contradictions: list[tuple[FactId, FactId]] = Field(default_factory=list)


def _same_assertion(first: ClinicalFact, second: ClinicalFact) -> bool:
    return (
        first.category == second.category
        and first.subject == second.subject
        and first.asserted_by == second.asserted_by
        and first.negated == second.negated
        and first.certainty == second.certainty
        and first.attributes == second.attributes
        and first.normalized_code == second.normalized_code
        and first.observed_at == second.observed_at
        and (first.observed_at is not None or first.reported_at == second.reported_at)
    )


def run_reconciliation(
    input: ReconciliationInput,
    *,
    settings: Settings | None = None,
    replay: Path | None = None,
    record: Path | None = None,
    synthetic: bool = False,
    budget: llm.Budget | None = None,
    max_input_tokens: int | None = None,
    max_output_tokens: int = 4096,
) -> ReconciliationResult:
    by_id = {fact.id: fact for fact in input.facts}
    if len(by_id) != len(input.facts):
        raise ValueError("Accepted fact IDs must be unique")
    if len(by_id) < 2:
        return ReconciliationResult(facts=input.facts)

    matches = llm.complete(
        "reconciliation", input, ReconciliationMatches,
        settings=settings, replay=replay, record=record, synthetic=synthetic,
        budget=budget, max_input_tokens=max_input_tokens, max_output_tokens=max_output_tokens,
    )
    conflicts = set()
    for left, right in matches.contradictions:
        if left == right or left not in by_id or right not in by_id:
            continue
        first, second = by_id[left], by_id[right]
        if first.subject == second.subject:
            conflicts.add(tuple(sorted((left, right))))

    positions = {fact_id: index for index, fact_id in enumerate(by_id)}
    groups = set()
    for ids in matches.duplicates:
        members = set(ids)
        if len(ids) < 2 or len(members) != len(ids) or not members <= by_id.keys():
            continue
        group = tuple(sorted(ids, key=positions.__getitem__))
        first = by_id[group[0]]
        if any(not _same_assertion(first, by_id[fact_id]) for fact_id in group[1:]):
            continue
        if any(left in members and right in members for left, right in conflicts):
            continue
        groups.add(group)

    usage = Counter(fact_id for group in groups for fact_id in group)
    replacements = {}
    superseded_by = {}
    for group in sorted(groups, key=lambda group: positions[group[0]]):
        if any(usage[fact_id] > 1 for fact_id in group):
            continue
        evidence = []
        seen = set()
        for fact_id in group:
            for item in by_id[fact_id].evidence:
                key = (item.chat_id, item.message_id, item.quote)
                if key not in seen:
                    evidence.append(item)
                    seen.add(key)
        replacement = by_id[group[0]].model_copy(update={"id": uuid4().hex, "evidence": evidence})
        replacements[group[0]] = replacement
        superseded_by.update(dict.fromkeys(group, replacement.id))

    facts = [
        replacements.get(fact.id, fact)
        for fact in input.facts
        if fact.id in replacements or fact.id not in superseded_by
    ]
    active_positions = {fact.id: index for index, fact in enumerate(facts)}
    # Keep pair order stable even when replacement IDs change.
    contradictions = {
        tuple(sorted(
            (superseded_by.get(left, left), superseded_by.get(right, right)),
            key=active_positions.__getitem__,
        ))
        for left, right in conflicts
    }
    return ReconciliationResult(
        facts=facts,
        superseded_by=superseded_by,
        contradictions=sorted(
            contradictions, key=lambda pair: (active_positions[pair[0]], active_positions[pair[1]]),
        ),
    )
