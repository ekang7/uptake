from copy import deepcopy

import pytest

from app.validators.grounding import validate_questions

SOURCE = "https://medical.test/page"
UNFETCHED = "https://medical.test/unfetched"
OFF_LIST = "https://off-list.test/page"


def question(**changes):
    return {
        "id": "q1",
        "kind": "form_filling",
        "text": "When did it start?",
        "answer_type": "free_text",
        "target_field_ids": ["subjective.onset"],
        "clinical_rationale": "Clarify the timeline.",
        "evidence_snippets": [],
        "sources": [],
        "priority": 1,
        **changes,
    }


def context_question():
    return question(
        kind="context_enriching",
        target_field_ids=[],
        evidence_snippets=[[
            {"quote": "It burns", "message_id": "m1"},
            {"quote": "skin finding", "source_url": SOURCE},
        ]],
        sources=[SOURCE],
    )


def validate(*records):
    return validate_questions(
        list(records),
        open_gaps={"subjective.onset", "subjective.duration"},
        messages={"m1": "It burns today.", "m2": "It started yesterday."},
        fetched_pages={SOURCE: "A skin finding was noted.", OFF_LIST: "A skin finding was noted."},
        is_allowed_url={SOURCE, UNFETCHED}.__contains__,
    )


@pytest.mark.parametrize("make_question", [question, context_question])
def test_accepts_grounded_question_without_mutating_input(make_question):
    record = make_question()
    original = deepcopy(record)
    accepted, rejected = validate(record)
    assert [item.id for item in accepted] == [record["id"]]
    assert not rejected
    assert original == record


@pytest.mark.parametrize("fields", [[], ["subjective.onset", "subjective.closed"]])
def test_form_must_target_open_gaps(fields):
    record = question(target_field_ids=fields)
    assert validate(record) == ([], [record])


def test_gap_can_be_targeted_once_per_round():
    first, second = question(), question(id="q2")
    accepted, rejected = validate(first, second)
    assert [item.id for item in accepted] == ["q1"]
    assert rejected == [second]


def test_duplicate_question_ids_are_rejected():
    first, second = question(), question(target_field_ids=["subjective.duration"])
    assert validate(first, second) == ([], [first, second])


@pytest.mark.parametrize("make_question", [question, context_question])
@pytest.mark.parametrize("rationale", [None, " "])
def test_clinical_rationale_is_required(make_question, rationale):
    record = make_question()
    if rationale is None:
        del record["clinical_rationale"]
    else:
        record["clinical_rationale"] = rationale
    assert validate(record) == ([], [record])


@pytest.mark.parametrize("pair_case", ["empty", "reversed", "missing patient", "missing source"])
def test_context_requires_ordered_complete_evidence_pair(pair_case):
    record = context_question()
    patient, source = record["evidence_snippets"][0]
    record["evidence_snippets"] = {
        "empty": [],
        "reversed": [[source, patient]],
        "missing patient": [[None, source]],
        "missing source": [[patient, None]],
    }[pair_case]
    assert validate(record) == ([], [record])


@pytest.mark.parametrize("quote", ["", "   "])
@pytest.mark.parametrize("index", [0, 1], ids=["patient", "external"])
def test_context_rejects_empty_or_whitespace_quotes(index, quote):
    record = context_question()
    record["evidence_snippets"][0][index]["quote"] = quote
    assert validate(record) == ([], [record])


@pytest.mark.parametrize(("index", "changes"), [
    pytest.param(0, {"quote": "it burns"}, id="non-verbatim-patient-quote"),
    pytest.param(0, {"message_id": "m2"}, id="wrong-message"),
    pytest.param(0, {"message_id": "unknown"}, id="unknown-message"),
    pytest.param(1, {"quote": "Skin finding"}, id="non-verbatim-external-quote"),
    pytest.param(1, {"source_url": UNFETCHED}, id="unfetched-page"),
    pytest.param(1, {"source_url": OFF_LIST}, id="off-list-fetched-page"),
])
def test_invalid_citations_are_rejected(index, changes):
    record = context_question()
    record["evidence_snippets"][0][index].update(changes)
    assert validate(record) == ([], [record])


def test_off_list_source_is_rejected_even_with_grounded_pair():
    record = context_question()
    record["sources"] = [OFF_LIST]
    assert validate(record) == ([], [record])


def test_unknown_question_kind_is_rejected():
    record = question(kind="unknown")
    assert validate(record) == ([], [record])


@pytest.mark.parametrize("record", [None, "malformed", 1])
def test_malformed_batch_items_are_rejected_without_crashing(record):
    assert validate(record) == ([], [record])


def test_fetched_url_keys_use_http_url_normalization():
    record = context_question()
    record["evidence_snippets"][0][1]["source_url"] = "https://medical.test"
    accepted, rejected = validate_questions(
        [record], open_gaps=set(), messages={"m1": "It burns today."},
        fetched_pages={"https://medical.test/": "A skin finding was noted."},
        is_allowed_url=lambda url: url == "https://medical.test/" or url == SOURCE,
    )
    assert len(accepted) == 1
    assert not rejected
