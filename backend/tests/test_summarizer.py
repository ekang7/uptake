import json
from pathlib import Path

import pytest

from app.agents import summarizer
from app.agents.summarizer import AI_SUGGESTED, HPI, HPIOut, HPIPick, build_summary, run_summarizer
from app.intake_form import load_intake_form
from app.models import (
    ClinicalFact, Evidence, GroundTruthFact, SourceMessage, SummarizerIn,
)

PATIENTS = Path(__file__).resolve().parents[2] / "fixtures" / "patients"


def label_facts(pid: str) -> list[ClinicalFact]:
    """labels.json facts as extractor output."""
    labels = json.loads((PATIENTS / pid / "labels.json").read_text())["facts"]
    return [
        ClinicalFact(
            id=f"{pid}-f{i}", category=g.category, name=g.name, negated=g.negated, subject=g.subject,
            asserted_by=g.asserted_by, certainty="confirmed", field_ids=g.field_ids,
            evidence=[Evidence(chat_id=g.chat_id, message_id=g.message_id, quote=g.quote)],
        )
        for i, g in enumerate(GroundTruthFact.model_validate(x) for x in labels)
    ]


@pytest.mark.parametrize("pid", [f"p{i:02}" for i in range(1, 11)])
def test_acceptance(pid):
    """Replays recorded model output over every fixture patient."""
    facts = label_facts(pid)
    out = run_summarizer(SummarizerIn(facts=facts))
    form = load_intake_form()
    by_id = {f.id: f for f in facts}
    fields = out.subjective + out.patient_notes

    # Content only in target fields of S and patient_notes: O, A, P and clinician_only stay empty.
    for f in out.subjective:
        assert form.is_target(f.field_id)
        assert f.field_id.startswith(summarizer.S_SECTIONS)
    assert all(f.field_id.startswith("patient_notes.") for f in out.patient_notes)
    order = form.field_ids()
    for part in (out.subjective, out.patient_notes):
        assert [f.field_id for f in part] == sorted((f.field_id for f in part), key=order.index)

    assert next(f for f in out.subjective if f.field_id == HPI).sentences
    assert all(s.fact_ids and set(s.fact_ids) <= by_id.keys() for f in fields for s in f.sentences)
    for f in out.subjective:
        for s in f.sentences:
            for i in s.fact_ids:
                relative = f.field_id == summarizer.FAMILY_HISTORY and by_id[i].subject.startswith("family:")
                assert by_id[i].subject == "self" or relative
                assert by_id[i].asserted_by != "ai_suggestion"


def fact(id, **kw):
    base = dict(
        id=id, category="symptom", name=id, negated=False, subject="self", asserted_by="patient",
        certainty="confirmed", field_ids=["chief_complaint.primary_dermatology_concern"],
        evidence=[Evidence(chat_id="c", message_id="m", quote=f"quote {id}")],
    )
    return ClinicalFact(**base | kw)


def test_code_side_checks(monkeypatch):
    facts = [
        fact("own"),
        fact("ai", category="condition", asserted_by="ai_suggestion"),
        fact("mum", subject="family:mother"),
        fact("old", superseded_by="own"),
        fact("bp", category="self_reported_measurement", field_ids=[]),
        fact("ask", category="patient_question"),
        fact("plan", field_ids=["plan.patient_education", "patient_information.patient_details.provider"]),
    ]
    seen = []

    def fake(agent, input, output_type):
        seen.extend(f.id for f in input.facts)
        return HPIOut(sentences=[
            HPIPick(fact_ids=["own"]),
            HPIPick(fact_ids=[]),
            HPIPick.model_validate({}),
            HPIPick(fact_ids=["own", "nope"]),
            HPIPick(fact_ids=["ai"]),
            HPIPick(fact_ids=["mum"]),
        ])

    monkeypatch.setattr(summarizer, "complete", fake)
    out = run_summarizer(SummarizerIn(facts=facts))
    assert seen == ["own", "bp", "plan"]
    s = {f.field_id: f.sentences for f in out.subjective}
    assert [x.text for x in s[HPI]] == ['Own']
    assert [x.text for x in s["chief_complaint.primary_dermatology_concern"]] == ['Own']
    assert set(s) == {HPI, "chief_complaint.primary_dermatology_concern"}
    notes = {f.field_id: [x.text for x in f.sentences] for f in out.patient_notes}
    assert notes[AI_SUGGESTED] == ['AI-suggested, not diagnosed: ai']
    assert notes[summarizer.MEASUREMENTS] == ['Patient-reported: bp']
    assert notes[summarizer.QUESTIONS] == ['Patient question: ask']


def test_hpi_cannot_say_more_than_its_facts(monkeypatch):
    # The model once could attach "reports fever" to an itching fact; now it has nowhere to put text.
    with pytest.raises(ValueError):
        HPIOut.model_validate({"sentences": [{"text": "Patient reports fever", "fact_ids": ["itch"]}]})
    monkeypatch.setattr(summarizer, "complete", lambda *a: HPIOut(sentences=[HPIPick(fact_ids=["itch"])]))
    out = run_summarizer(SummarizerIn(facts=[fact("itch", field_ids=[], asserted_by="clinician_reported")]))
    assert out.subjective[0].sentences[0].text == 'Per clinician, itch'


def test_relatives_only_in_family_history(monkeypatch):
    monkeypatch.setattr(summarizer, "complete", lambda *a: pytest.fail("called"))
    both = [summarizer.FAMILY_HISTORY, "chief_complaint.primary_dermatology_concern"]
    out = run_summarizer(SummarizerIn(facts=[
        fact("psoriasis", subject="family:mother", field_ids=both),
        fact("eczema", subject="family:father", negated=True, field_ids=both),
        fact("ai", subject="family:mother", asserted_by="ai_suggestion", field_ids=both),
        fact("other", subject="other", field_ids=both),
        fact("unmapped", subject="family:mother"),
    ]))
    assert [(f.field_id, [s.text for s in f.sentences]) for f in out.subjective] == [(
        summarizer.FAMILY_HISTORY,
        ['Mother: psoriasis', 'Father: no eczema'],
    )]


def test_no_own_facts_skips_the_model(monkeypatch):
    monkeypatch.setattr(summarizer, "complete", lambda *a: pytest.fail("called"))
    assert run_summarizer(SummarizerIn(facts=[])).subjective == []


def test_provenance():
    def message(id, timestamp):
        return SourceMessage(
            id=id, source="paste", chat_id="c", chat_title="t", role="user", timestamp=timestamp, text="x"
        )

    out = run_summarizer(SummarizerIn(facts=[]))
    summary = build_summary(
        out, [message("1", "2026-03-01T00:00:00"), message("2", None)], [], []
    )
    assert [c.chat_id for c in summary.provenance.chats] == ["c"]
    assert summary.provenance.date_from == summary.provenance.date_to


def test_lines_summarize_without_quotes(monkeypatch):
    rash = fact("itchy rash", attributes={"onset": "two weeks ago", "location": "elbows", "severity_0_10": 4})
    monkeypatch.setattr(summarizer, "complete", lambda *a: HPIOut(sentences=[HPIPick(fact_ids=[rash.id])]))
    out = run_summarizer(SummarizerIn(facts=[rash, fact("acne", negated=True), fact("acne2", negated=True, name="acne")]))
    s = {f.field_id: [x.text for x in f.sentences] for f in out.subjective}
    assert s[HPI] == ["Itchy rash (onset two weeks ago, elbows, severity 4/10)"]
    assert s["chief_complaint.primary_dermatology_concern"] == [
        "Itchy rash (onset two weeks ago, elbows, severity 4/10)", "No acne",
    ]
    assert not any("quote" in t for ts in s.values() for t in ts)
