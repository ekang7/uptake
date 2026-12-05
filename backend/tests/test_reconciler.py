from datetime import UTC, datetime

from app import llm
from app.agents.reconciler import Decisions, run_reconciler
from app.models import ClinicalFact, ReconcilerIn


def fact(id, quote, month, **kw):
    base = dict(id=id, category="symptom", name="elbow itch", negated=False, subject="self", asserted_by="patient",
                certainty="confirmed", reported_at=datetime(2026, month, 5, tzinfo=UTC),
                field_ids=["subjective.presenting_concern.history_of_present_illness"],
                evidence=[{"chat_id": "c", "message_id": f"m-{id}", "quote": quote}])
    return ClinicalFact(**{**base, **kw})


def test_replayed_change_duplicate_and_contradiction():
    facts = [
        fact("sev-jan", "The itch on my elbows is 4 out of 10.", 1, attributes={"severity_0_10": 4}),
        fact("sev-mar", "The elbow itch is now 7 out of 10.", 3, attributes={"severity_0_10": 7}),
        fact("cream-a", "I use hydrocortisone 1% cream.", 1, category="medication", name="hydrocortisone 1% cream"),
        fact("cream-b", "I use hydrocortisone 1% cream.", 2, category="medication", name="hydrocortisone 1% cream"),
        fact("onset-a", "The rash started two weeks ago.", 5, name="rash onset", attributes={"onset": "late April 2026"}),
        fact("onset-b", "The rash has been going on since January.", 5, name="rash onset", attributes={"onset": "January 2026"}),
    ]
    out = run_reconciler(ReconcilerIn(facts=facts))
    by_id = {f.id: f for f in out.facts}
    assert by_id["sev-jan"].superseded_by == "sev-mar" and not by_id["sev-mar"].superseded_by
    merged = by_id[by_id["cream-a"].superseded_by]
    assert by_id["cream-b"].superseded_by == merged.id and len(merged.evidence) == 2
    assert [sorted(c.fact_ids) for c in out.contradictions] == [["onset-a", "onset-b"]]
    assert not by_id["onset-a"].superseded_by and not by_id["onset-b"].superseded_by
    assert out.contradictions[0].field_ids == facts[0].field_ids
    assert all(by_id[f.id].evidence == f.evidence for f in facts)  # append-only


def test_refuses_to_join_across_attribution(monkeypatch):
    facts = [
        fact("a", "itch", 1),
        fact("b", "itch", 2, subject="family:mother"),
        fact("c", "itch", 3, asserted_by="ai_suggestion"),
        fact("d", "itch", 4, negated=True),
    ]
    decisions = Decisions(duplicates=[{"fact_ids": ["a", "b"]}, {"fact_ids": ["a", "unknown"]}],
                          changes=[{"fact_ids": ["a", "c"]}])
    decisions.duplicates.append(decisions.duplicates[0].model_copy(update={"fact_ids": ["a", "d"]}))
    monkeypatch.setattr(llm, "complete", lambda *a: decisions)
    out = run_reconciler(ReconcilerIn(facts=facts))
    assert out.facts == facts and out.contradictions == []


def test_a_dated_stop_supersedes_but_is_never_merged(monkeypatch):
    taking = fact("a", "I take cetirizine.", 1, category="medication", name="cetirizine")
    stopped = fact("b", "I stopped cetirizine.", 2, category="medication", name="cetirizine", negated=True)
    ids = [{"fact_ids": ["b", "a"]}]
    monkeypatch.setattr(llm, "complete", lambda *a: Decisions(changes=ids))
    out = run_reconciler(ReconcilerIn(facts=[taking, stopped]))
    assert [f.superseded_by for f in out.facts] == ["b", None]
    monkeypatch.setattr(llm, "complete", lambda *a: Decisions(duplicates=ids))
    assert run_reconciler(ReconcilerIn(facts=[taking, stopped])).facts == [taking, stopped]
    monkeypatch.setattr(llm, "complete", lambda *a: Decisions(changes=ids))
    same_day = [taking, stopped.model_copy(update={"reported_at": taking.reported_at})]
    assert run_reconciler(ReconcilerIn(facts=same_day)).facts == same_day


def test_one_live_fact_needs_no_call(monkeypatch):
    monkeypatch.setattr(llm, "complete", None)
    facts = [fact("a", "itch", 1), fact("b", "itch", 2, superseded_by="a")]
    assert run_reconciler(ReconcilerIn(facts=facts)).facts == facts
