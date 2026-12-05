"""LLM output is replayed from cassettes; validators and clinical_tables are stubbed."""

import sys
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app import llm
from app.agents.extractor import AI_FIELD, run_extractor
from app.intake_form import is_target, target_field_ids
from app.models import ClinicalFact, ExtractorIn, ExtractorOut, SourceMessage, quote_in


def check_fact(fact, messages):
    return [
        f"{fact.id}: bad evidence"
        for e in fact.evidence
        if e.message_id not in messages or not quote_in(messages[e.message_id].text, e.quote)
    ]


@pytest.fixture(autouse=True)
def stubs(monkeypatch):
    monkeypatch.setitem(sys.modules, "app.validators", SimpleNamespace(check_fact=check_fact))
    tables = SimpleNamespace(search=lambda table, term: [("L20.9", "Atopic dermatitis, unspecified")])
    monkeypatch.setitem(sys.modules, "app.tools.clinical_tables", tables)


def message(id, role, text, chat="c1", day=1):
    return SourceMessage(id=id, source="chatgpt", chat_id=chat, chat_title="Skin", role=role,
                         timestamp=datetime(2026, 3, day, tzinfo=UTC), text=text)


CHAT = [
    message("m1", "user", "I have an itchy rash on both elbows. It started two weeks ago. I have not had any fever. "
                          "My mom has psoriasis."),
    message("m2", "assistant", "This could be a flare of atopic dermatitis."),
]


def test_replayed_extraction_keeps_attribution():
    facts = run_extractor(ExtractorIn(messages=CHAT)).facts
    texts = {m.id: m.text for m in CHAT}
    assert all(quote_in(texts[e.message_id], e.quote) for f in facts for e in f.evidence)
    assert all(is_target(i) for f in facts for i in f.field_ids)
    assert any(f.negated and "fever" in f.name.lower() for f in facts)
    assert any(f.subject == "family:mother" for f in facts)
    ai = [f for f in facts if f.asserted_by == "ai_suggestion"]
    assert ai and all(f.field_ids == [AI_FIELD] for f in ai)


def fact(message_id="m1", quote="itchy rash", **kw):
    base = dict(id="x", category="symptom", name="rash", negated=False, subject="self", asserted_by="patient",
                certainty="confirmed", evidence=[{"chat_id": "c1", "message_id": message_id, "quote": quote}])
    return ClinicalFact(**{**base, **kw})


def fake_llm(monkeypatch, *facts):
    sent = []

    def complete(agent, input, output_type):
        sent.append(input)
        return ExtractorOut(facts=list(facts))

    monkeypatch.setattr(llm, "complete", complete)
    return sent


def test_drops_unsupported_facts_and_overrides_model_claims(monkeypatch, caplog):
    fake_llm(
        monkeypatch,
        fact(quote="not in the message", name="invented"),
        fact("m2", "atopic dermatitis", category="condition", name="atopic dermatitis",
             field_ids=["assessment.dermatologic_clinical_interpretation"]),
        fact(field_ids=["nonsense", "chief_complaint.primary_dermatology_concern"], superseded_by="y"),
    )
    ai, rash = run_extractor(ExtractorIn(messages=CHAT)).facts
    assert "dropped a fact" in caplog.text and "invented" not in caplog.text
    assert (ai.asserted_by, ai.field_ids, ai.normalized_code.code) == ("ai_suggestion", [AI_FIELD], "L20.9")
    assert rash.field_ids == ["chief_complaint.primary_dermatology_concern"]
    assert rash.superseded_by is None and rash.reported_at == CHAT[0].timestamp and rash.id.startswith("f-")


def test_chronological_per_conversation_with_existing_facts_as_context(monkeypatch):
    sent = fake_llm(monkeypatch)
    later, earlier = message("a", "user", "later", "late", 9), message("b", "user", "earlier", "early", 2)
    existing = [fact()]
    assert run_extractor(ExtractorIn(messages=[later, earlier], existing_facts=existing)).facts == []
    assert [i.messages[0].chat_id for i in sent] == ["early", "late"]
    assert all(i.existing_facts == existing for i in sent)


def test_prompt_lists_every_target_field():
    prompt = (llm.PROMPTS / "extractor.md").read_text().splitlines()
    assert set(target_field_ids()) <= set(prompt)
