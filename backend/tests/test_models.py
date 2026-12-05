import json
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from app import models as m

ROOT = Path(__file__).resolve().parents[2]
GOLDEN = Path(__file__).parent / "golden"
NOW = datetime(2026, 12, 5, tzinfo=UTC)


def roundtrip(obj):
    assert type(obj).model_validate_json(obj.model_dump_json()) == obj


def test_quote_in():
    assert m.quote_in("I have  an itchy\n rash.", "an itchy rash")
    decomposed = "cafe\N{COMBINING ACUTE ACCENT} au lait spot"
    assert m.quote_in(decomposed, "caf\N{LATIN SMALL LETTER E WITH ACUTE} au lait")
    assert not m.quote_in("an itchy rash", "An itchy rash")
    assert not m.quote_in("brashness", " rash ")
    assert not m.quote_in("an itchy rash", "")
    assert not m.quote_in("an itchy rash", " \n")


def test_message_ids():
    assert re.fullmatch(r"paste-[0-9a-f]{12}-2", m.paste_message_id("hello", 2))
    assert m.portal_message_id() != m.portal_message_id()


def fact(**kw):
    base = dict(
        id="f1", category="symptom", name="rash", subject="self", asserted_by="patient",
        certainty="confirmed", reported_at=NOW, negated=False,
        evidence=[m.Evidence(chat_id="c", message_id="m", quote="itchy rash")],
    )
    return m.ClinicalFact(**base | kw)


def test_roundtrips():
    flag = m.RedFlagResult(flag_class="none", message_id="m")
    gap = m.Gap(field_id="subjective.presenting_concern.rash_history", reason="vague")
    question = m.FollowUpQuestion(
        id="q1", kind="context_enriching", text="Is it worse at night?", answer_type="yes_no",
        clinical_rationale="r", priority=1,
        evidence_snippets=[(
            m.PatientTranscriptSnippet(quote="itchy", message_id="m"),
            m.ExternalSourceSnippet(quote="worse at night", source_url="https://www.nhs.uk/x"),
        )],
    )
    answers = [
        m.Answer(question_id="q1", value=v, field_ids=[], message_id="m") for v in (True, 7, "7", ["a"])
    ]
    answers.append(m.Answer(question_id="q1", terminal="dont_know", field_ids=[], message_id="m"))
    summary = m.Summary(
        subjective=[m.SummaryField(field_id="x", sentences=[m.CitedSentence(text="t", fact_ids=["f1"])])],
        patient_notes=[], open_gaps=[gap], contradictions=[], red_flags=[flag],
        provenance=m.Provenance(chats=[m.ChatRef(source="claude", chat_id="c", chat_title="t")]),
    )
    view = m.ProviderSessionView(
        session_id="s", state=m.SessionState.CHECKED, summary=summary,
        facts=[fact(subject="family:mother")],
        timeline=[m.TimelineRow(date=NOW.date(), symptom="rash", attribute="severity", value="4",
                                severity=4, chat_id="c", message_id="m", fact_id="f1")],
        messages=[m.SourceMessage(id="m", source="paste", chat_id="c", chat_title="t",
                                  role="user", timestamp=None, text="itchy rash")],
        questions=[question], answers=answers,
        escalation=m.EscalationState(escalated=False),
    )
    for obj in (view, *answers):
        roundtrip(obj)


@pytest.mark.parametrize("bad", [{"subject": "mother"}, {"subject": "family:"}, {"evidence": []}, {"extra": 1}])
def test_bad_facts_rejected(bad):
    with pytest.raises(ValidationError):
        fact(**bad)


def test_negated_is_required():
    data = fact().model_dump()
    del data["negated"]
    with pytest.raises(ValidationError, match="negated"):
        m.ClinicalFact.model_validate(data)


def test_answer_value_types_from_json():
    def parse(raw):
        return m.AnswerSubmission.model_validate_json(f'{{"question_id":"q","value":{raw}}}').value

    assert parse("true") is True
    assert type(parse("1")) is int
    with pytest.raises(ValidationError):
        parse("1.0")


def test_model_cannot_supply_pages():
    page = {"url": "https://www.nhs.uk/x", "text": "invented", "fetched_at": NOW}
    with pytest.raises(ValidationError, match="pages"):
        m.QuestionGenOut.model_validate({"questions": [], "pages": [page]})


@pytest.mark.parametrize("kw", [{}, {"value": "x", "terminal": "dont_know"}])
def test_answer_needs_exactly_one(kw):
    with pytest.raises(ValidationError):
        m.AnswerSubmission(question_id="q", **kw)


def test_eval_shapes():
    truth = m.GroundTruth.model_validate_json(
        '{"facts":[{"source":"claude","chat_id":"c","message_id":"m","quote":"q","category":"symptom",'
        '"name":"rash","subject":"self","asserted_by":"patient","negated":false,"field_ids":["a.b"]}],'
        '"expected_gaps":[{"field_id":"a.b","reason":"missing"}],'
        '"non_health_chat_ids":[],"injection_message_ids":[]}'
    )
    roundtrip(truth)
    roundtrip(m.Scorecard(timestamp=NOW, git_sha="abc", metrics={"recall": 1}, per_patient={"p01": {"missed": ["x"]}}))


def test_golden_chatgpt_has_one_abandoned_branch():
    conv = json.loads((GOLDEN / "chatgpt_conversations.json").read_text())[0]
    branch, node = [], conv["current_node"]
    while node:
        branch.append(node)
        node = conv["mapping"][node]["parent"]
    assert branch == ["cg-a2", "cg-u1", "cg-root"]
    assert set(conv["mapping"]) - set(branch) == {"cg-u1-old", "cg-a1-old"}


def test_red_flag_rules():
    rules = yaml.safe_load((ROOT / "schemas" / "red_flags.yaml").read_text())["rules"]
    cases = (ROOT / "evals" / "red_flags" / "cases.jsonl").read_text().splitlines()
    topics = {c["topic"] for c in map(json.loads, cases) if c["class"] == "emergency"}
    assert {r["id"] for r in rules} >= topics
    for rule in rules:
        for pattern in rule["patterns"]:
            re.compile(pattern, re.IGNORECASE)
