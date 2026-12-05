from datetime import UTC, datetime

import pytest

from app import validators as v
from app.models import (
    ClinicalFact,
    Evidence,
    ExternalSourceSnippet,
    FetchedPage,
    FollowUpQuestion,
    PatientTranscriptSnippet,
    SourceMessage,
)

NOW = datetime(2026, 12, 5, tzinfo=UTC)
MSG = SourceMessage(
    id="m1", source="paste", chat_id="c1", chat_title="t", role="user", timestamp=None,
    text="I have an itchy rash on my elbow.",
)
MESSAGES = {"m1": MSG}
PAGE = FetchedPage(
    url="https://www.nhs.uk/conditions/rash/", text="Rashes can be worse at night.", fetched_at=NOW,
)
OPEN = {"subjective.presenting_concern.rash_history"}


def fact(**kw):
    base = {
        "id": "f1", "category": "symptom", "name": "rash", "subject": "self", "asserted_by": "patient",
        "certainty": "confirmed", "negated": False,
        "evidence": [Evidence(chat_id="c1", message_id="m1", quote="itchy rash")],
    }
    return ClinicalFact(**base | kw)


def ctx_question(**kw):
    base = {
        "id": "q1", "kind": "context_enriching", "text": "Is it worse at night?", "answer_type": "yes_no",
        "clinical_rationale": "Timing helps separate causes.", "priority": 2,
        "evidence_snippets": [(
            PatientTranscriptSnippet(quote="itchy rash", message_id="m1"),
            ExternalSourceSnippet(quote="worse at night", source_url=PAGE.url),
        )],
    }
    return FollowUpQuestion(**base | kw)


def form_question(**kw):
    base = {
        "id": "q2", "kind": "form_filling", "text": "When did the rash start?", "answer_type": "free_text",
        "target_field_ids": ["subjective.presenting_concern.rash_history"],
        "clinical_rationale": "Fills an open gap.", "priority": 1,
    }
    return FollowUpQuestion(**base | kw)


def check(q):
    return v.check_question(q, OPEN, MESSAGES, [PAGE])


def test_fact_grounded():
    assert v.check_fact(fact(), MESSAGES) == []


def test_fact_quote_must_be_in_message():
    assert "quote not in message" in v.check_fact(fact(evidence=[Evidence(chat_id="c1", message_id="m1", quote="sore knee")]), MESSAGES)[0]


def test_fact_evidence_chat_must_match_message():
    assert "not in chat" in v.check_fact(fact(evidence=[Evidence(chat_id="c9", message_id="m1", quote="itchy rash")]), MESSAGES)[0]


def test_fact_message_must_exist():
    assert "not found" in v.check_fact(fact(evidence=[Evidence(chat_id="c1", message_id="m9", quote="itchy rash")]), MESSAGES)[0]


def test_grounded_context_question_passes():
    assert check(ctx_question()) == []


def test_grounded_form_question_passes():
    assert check(form_question()) == []


def test_form_question_needs_targets():
    assert "needs target_field_ids" in check(form_question(target_field_ids=[]))[0]


def test_form_question_target_must_be_open_gap():
    assert "not an open gap" in check(form_question(target_field_ids=["subjective.other"]))[0]


def test_context_question_needs_evidence_pair():
    assert "needs at least one evidence pair" in check(ctx_question(evidence_snippets=[]))[0]


@pytest.mark.parametrize(
    "message, evidence, error",
    [
        ({"timestamp": NOW}, [("m1", "itchy rash")], None),
        ({"timestamp": NOW}, [], "needs at least one history quote"),
        ({}, [("m1", "itchy rash")], "must cite a dated patient message"),
        ({"timestamp": NOW, "role": "assistant"}, [("m1", "itchy rash")], "must cite a dated patient message"),
        ({"timestamp": NOW}, [("missing", "itchy rash")], "must cite a dated patient message"),
        ({"timestamp": NOW}, [("m1", "itchy rash"), ("m1", "sore knee")], "quote not in message"),
    ],
)
def test_history_question_grounding(message, evidence, error):
    q = FollowUpQuestion(
        id="q3", kind="history_update", text="Do you still get an itchy rash?",
        answer_type="yes_no", clinical_rationale="Checks whether the symptom persists.", priority=2,
        history_evidence=[PatientTranscriptSnippet(message_id=id, quote=quote) for id, quote in evidence],
    )
    errors = v.check_question(q, OPEN, {"m1": MSG.model_copy(update=message)}, [])
    if error is None:
        assert errors == []
    else:
        assert len(errors) == 1 and error in errors[0]


def test_history_question_rejects_external_citations_and_diagnoses():
    q = ctx_question(kind="history_update", text="Do you still have eczema?", history_evidence=[
        PatientTranscriptSnippet(message_id="m1", quote="itchy rash"),
    ])
    assert v.check_question(q, OPEN, {"m1": MSG.model_copy(update={"timestamp": NOW})}, [PAGE]) == [
        "q1: history_update cannot cite external sources", "q1: names a diagnosis",
    ]


def test_rationale_required():
    assert "clinical_rationale is empty" in check(ctx_question(clinical_rationale=" "))[0]


def test_patient_quote_must_be_in_message():
    q = ctx_question(evidence_snippets=[(PatientTranscriptSnippet(quote="sore knee", message_id="m1"), ExternalSourceSnippet(quote="worse at night", source_url=PAGE.url))])
    assert "patient quote not in message" in check(q)[0]


def test_source_must_be_on_allowlist():
    q = ctx_question(evidence_snippets=[(PatientTranscriptSnippet(quote="itchy rash", message_id="m1"), ExternalSourceSnippet(quote="worse at night", source_url="https://example.com/rash"))])
    assert "not an allowlisted http(s) URL" in check(q)[0]


def test_lookalike_domain_is_not_allowlisted():
    q = ctx_question(evidence_snippets=[(PatientTranscriptSnippet(quote="itchy rash", message_id="m1"), ExternalSourceSnippet(quote="worse at night", source_url="https://evilnhs.uk/rash"))])
    assert "not an allowlisted http(s) URL" in check(q)[0]


def test_external_quote_must_be_in_fetched_page():
    q = ctx_question(evidence_snippets=[(PatientTranscriptSnippet(quote="itchy rash", message_id="m1"), ExternalSourceSnippet(quote="worse in summer", source_url=PAGE.url))])
    assert "external quote not in fetched page" in check(q)[0]


def test_quote_found_in_any_snapshot_of_the_url():
    stale = FetchedPage(url=PAGE.url, text="Old copy.", fetched_at=NOW)
    q = ctx_question()
    assert v.check_question(q, OPEN, MESSAGES, [stale, PAGE]) == []


@pytest.mark.parametrize("url", ["http://[::1/rash", "ftp://www.nhs.uk/rash", "nhs.uk/rash", "https:///rash"])
def test_malformed_or_non_http_url_is_an_error_not_a_crash(url):
    q = ctx_question(evidence_snippets=[(PatientTranscriptSnippet(quote="itchy rash", message_id="m1"), ExternalSourceSnippet(quote="worse at night", source_url=url))])
    assert "not an allowlisted http(s) URL" in check(q)[0]


def test_external_source_must_have_been_fetched():
    q = ctx_question(evidence_snippets=[(PatientTranscriptSnippet(quote="itchy rash", message_id="m1"), ExternalSourceSnippet(quote="worse at night", source_url="https://www.cdc.gov/rash"))])
    assert "not in fetched page" in check(q)[0]


def test_choice_needs_opt_out_choices():
    q = ctx_question(answer_type="choice", choices=["Yes", "No"])
    assert "needs 'Not sure' and 'Prefer not to say'" in check(q)[0]


def test_choice_with_opt_outs_passes():
    q = ctx_question(answer_type="choice", choices=["Yes", "No", "Not sure", "Prefer not to say"])
    assert check(q) == []


@pytest.mark.parametrize("term", ["psoriasis", "ringworm", "urticaria"])
def test_question_must_not_name_a_diagnosis(term):
    assert "names a diagnosis" in check(ctx_question(text=f"Could this be {term}?"))[0]


def test_order_batch_keeps_first_question_per_gap():
    first = form_question(id="first", priority=3)
    second = form_question(id="second", priority=1)
    assert [q.id for q in v.order_batch([first, second])] == ["first"]


def test_order_batch_puts_genital_topics_last_despite_priority():
    routine = ctx_question(id="routine", text="Is the rash itchy?", priority=3)
    genital = ctx_question(id="genital", text="Any genital sores?", priority=1)
    field = form_question(id="field", target_field_ids=["subjective.condition_specific_history.mucosal_genital_skin_symptoms"], priority=1)
    assert v.order_batch([genital, routine, field])[0].id == "routine"


def test_order_batch_puts_sensitive_last():
    easy = ctx_question(id="easy", text="Is the rash itchy?", priority=3)
    sensitive = ctx_question(id="sens", text="Do you smoke or vape?", priority=1)
    urgent = ctx_question(id="urgent", text="Any fever?", priority=1)
    assert [q.id for q in v.order_batch([sensitive, easy, urgent])] == ["urgent", "easy", "sens"]


def test_form_fields_set_the_answer_input():
    from app.models import FieldInput
    narrative = FieldInput(answer_types=["free_text", "date", "scale"])
    inputs = {"n": narrative, "d": FieldInput(answer_types=["date"]),
              "c1": FieldInput(answer_types=["choice"], choices=["Itching", "Pain"]),
              "c2": FieldInput(answer_types=["choice"], choices=["Pain", "Fever"])}

    def q(targets, answer_type="free_text", kind="form_filling", **kw):
        return FollowUpQuestion(id="q", kind=kind, text="t", answer_type=answer_type, target_field_ids=targets,
                                clinical_rationale="r", priority=1, **kw)

    assert v.fit_to_form(q(["n"], "scale"), inputs).answer_type == "scale"
    assert v.fit_to_form(q(["n"], "yes_no"), inputs) is None
    assert v.fit_to_form(q(["n", "d"]), inputs) is None  # free text does not fit the date field
    checklist = v.fit_to_form(q(["c1", "c2"], "yes_no"), inputs)
    assert (checklist.answer_type, checklist.multiple) == ("choice", True)
    assert checklist.choices == ["Itching", "Pain", "Fever", "None of these", "Not sure", "Prefer not to say"]
    assert not v.check_question(checklist, {"c1", "c2"}, {}, [])
    assert v.fit_to_form(q(["c1", "n"]), inputs) is None
    unknown = q(["x"], "choice", choices=["a"])
    assert v.fit_to_form(unknown, inputs) is unknown
    extra = q([], "yes_no", kind="history_update")
    assert v.fit_to_form(extra, inputs) is extra
