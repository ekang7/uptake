"""Reconciliation pass (SPEC §3[C]). The model only decides which facts relate; code applies it,
so facts stay append-only and quotes are never rewritten."""

import hashlib
import logging
from datetime import UTC, datetime

from app import llm
from app.models import ClinicalFact, Contradiction, Model, ReconcilerIn, ReconcilerOut

log = logging.getLogger(__name__)


class Group(Model):
    fact_ids: list[str]


class Conflict(Model):
    fact_ids: list[str]
    description: str


class Decisions(Model):
    duplicates: list[Group] = []
    changes: list[Group] = []
    contradictions: list[Conflict] = []


def _when(fact: ClinicalFact):
    at = fact.reported_at or datetime.min.replace(tzinfo=UTC)
    return (fact.observed_at or at.date(), at)


def _union(lists) -> list:
    out = []
    for item in (i for items in lists for i in items):
        if item not in out:
            out.append(item)
    return out


def _merge(group: list[ClinicalFact]) -> ClinicalFact:
    """A new fact: the latest one, plus everything the earlier ones add. `group` is oldest first."""
    attributes: dict = {}
    for fact in group:
        attributes.update(fact.attributes.model_dump(exclude_none=True))
    data = group[-1].model_dump()
    data.update(
        id="f-" + hashlib.sha256("+".join(sorted(f.id for f in group)).encode()).hexdigest()[:16],
        attributes=attributes,
        evidence=_union([e.model_dump() for e in f.evidence] for f in group),
        field_ids=_union(f.field_ids for f in group),
        normalized_code=next((f.normalized_code for f in reversed(group) if f.normalized_code), None),
        observed_at=min((f.observed_at for f in group if f.observed_at), default=None),
    )
    return ClinicalFact.model_validate(data)


def run_reconciler(input: ReconcilerIn) -> ReconcilerOut:
    facts = {f.id: f for f in input.facts}
    live = [f for f in input.facts if not f.superseded_by]
    if len(live) < 2:
        return ReconcilerOut(facts=input.facts, contradictions=[])
    decisions = llm.complete("reconciler", ReconcilerIn(facts=live), Decisions)
    open_ids = {f.id for f in live}

    def members(ids: list[str]) -> list[ClinicalFact]:
        return sorted((facts[i] for i in dict.fromkeys(ids) if i in open_ids), key=_when)

    contradictions, disputed = [], set()
    for conflict in decisions.contradictions:
        group = members(conflict.fact_ids)
        if len(group) < 2:
            continue
        disputed.update(f.id for f in group)
        contradictions.append(Contradiction(
            fact_ids=[f.id for f in group],
            field_ids=_union(f.field_ids for f in group),
            description=conflict.description,
        ))

    def mergeable(ids: list[str], change: bool = False) -> list[ClinicalFact]:
        """Never join across who it is about or who said it; never hide a disputed fact. Presence may
        differ only in a change whose facts are all dated apart (a medication stopped, a rash gone)."""
        group = [f for f in members(ids) if f.id not in disputed]
        dated = all(f.observed_at or f.reported_at for f in group) and len({_when(f) for f in group}) == len(group)
        presence = {f.negated for f in group}
        if len({(f.category, f.subject, f.asserted_by) for f in group}) > 1 or (
            len(presence) > 1 and not (change and dated)
        ):
            log.warning("refused to join facts that differ in category, subject or asserted_by, or in presence without dates")
            return []
        return group if len(group) > 1 else []

    for decision in decisions.duplicates:
        if group := mergeable(decision.fact_ids):
            merged = _merge(group)
            facts[merged.id] = merged
            for f in group:
                facts[f.id] = f.model_copy(update={"superseded_by": merged.id})
                open_ids.discard(f.id)
    for decision in decisions.changes:
        # Each value stays its own fact with its own date; the chain is the history.
        group = mergeable(decision.fact_ids, change=True)
        for older, newer in zip(group, group[1:]):
            facts[older.id] = older.model_copy(update={"superseded_by": newer.id})
            open_ids.discard(older.id)
    return ReconcilerOut(facts=list(facts.values()), contradictions=contradictions)
