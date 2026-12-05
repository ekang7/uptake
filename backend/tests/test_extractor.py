"""LLM output is replayed from cassettes; the code-table lookup is stubbed (no network)."""

from datetime import UTC, datetime

import pytest

from app import llm
from app.agents.extractor import AI_FIELD, run_extractor
from app.intake_form import is_target, target_field_ids
from app.models import ClinicalFact, ExtractorIn, ExtractorOut, SourceMessage, quote_in
from app.tools import clinical_tables


@pytest.fixture(autouse=True)
def offline_codes(monkeypatch):
    monkeypatch.setattr(clinical_tables, "search", lambda table, term: [("L20.9", "Atopic dermatitis, unspecified")])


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
                certainty="confirmed", field_ids=["chief_complaint.primary_dermatology_concern"],
                evidence=[{"chat_id": "c1", "message_id": message_id, "quote": quote}])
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


def test_mixed_evidence_needs_the_patient_to_name_it(monkeypatch):
    def cite(name, *pairs):
        return fact(name=name, category="condition", field_ids=["chief_complaint.primary_dermatology_concern"],
                    evidence=[{"chat_id": "c1", "message_id": m, "quote": q} for m, q in pairs])

    suggestion = ("m2", "atopic dermatitis")
    fake_llm(monkeypatch, cite("atopic dermatitis", ("m1", "itchy rash"), suggestion),
             cite("psoriasis", ("m1", "My mom has psoriasis."), suggestion))
    unsupported, supported = run_extractor(ExtractorIn(messages=CHAT)).facts
    assert (unsupported.asserted_by, unsupported.field_ids) == ("ai_suggestion", [AI_FIELD])
    assert supported.asserted_by == "patient"


def test_drops_facts_without_a_target_field(monkeypatch):
    fake_llm(monkeypatch, fact(field_ids=["nonsense", "assessment.dermatologic_clinical_interpretation"]))
    assert run_extractor(ExtractorIn(messages=CHAT)).facts == []


def test_rejected_ids_stay_out_of_the_log(monkeypatch, caplog):
    fake_llm(monkeypatch, fact("secret-message-id"))
    run_extractor(ExtractorIn(messages=CHAT))
    assert "dropped a fact" in caplog.text and "secret-message-id" not in caplog.text


def test_turns_are_sorted_within_a_chat_unless_undated(monkeypatch):
    sent = fake_llm(monkeypatch)
    turns = [message("b", "user", "second", day=2), message("a", "user", "first", day=1)]
    run_extractor(ExtractorIn(messages=turns))
    run_extractor(ExtractorIn(messages=[m.model_copy(update={"timestamp": None}) for m in turns]))
    assert [[m.id for m in i.messages] for i in sent] == [["a", "b"], ["b", "a"]]


def test_metric_needs_the_concept_and_category(monkeypatch):
    monkeypatch.syspath_prepend(llm.ROOT)
    from evals.metrics_extraction import score

    label = {"message_id": "m1", "quote": "itchy rash", "name": "itchy rash", "category": "symptom",
             "subject": "self", "asserted_by": "patient", "negated": False}
    wrong = [fact(name="melanoma", category="condition"), fact(name="melanoma")]
    assert score([(wrong, CHAT, [label])])["extraction_recall"] == 0
    assert score([(wrong, CHAT, [label])])["extraction_precision"] == 0
    assert score([([fact(name="elbow rash")], CHAT, [label])])["extraction_recall"] == 1


def test_metric_says_why_facts_went_unmatched(monkeypatch):
    monkeypatch.syspath_prepend(llm.ROOT)
    from evals.metrics_extraction import score

    label = {"message_id": "m1", "quote": "itchy rash", "name": "itchy rash", "category": "symptom",
             "subject": "self", "asserted_by": "patient", "negated": False}
    facts = [fact(name="rash"), fact(name="melanoma", category="condition"),
             fact(name="what helps", category="patient_question", quote="fever"), fact(name="fever", quote="fever")]
    got = score([(facts, CHAT, [label])])
    assert got["extraction_precision"] == 0.25
    assert [got[f"extraction_unmatched_{k}"] for k in ("question", "on_label_quote", "other")] == [1, 1, 1]


def test_prompt_lists_every_target_field():
    prompt = (llm.PROMPTS / "extractor.md").read_text().splitlines()
    assert set(target_field_ids()) <= set(prompt)
