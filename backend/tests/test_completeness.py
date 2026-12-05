import json

import pytest

from app import llm
from app.agents.completeness import (
    AnsweredSpecificityInput, CompletenessInput, FieldCandidates, IndexedEvidence, IndexedField,
    IndexedSpecificityInput, IndexedSpecificityResult, MappedFact, MappedSpecificityResult,
    SpecificityInput, SpecificityResult, run_completeness,
)
from app.eval_completeness import score_completeness
from app.intake_form import load_intake_form
from app.models import Answer, ClinicalFact, FollowUpQuestion, Gap, SourceMessage

HPI = "subjective.presenting_concern.history_of_present_illness"
FAMILY = "subjective.treatment_and_background.family_history"
NAME = "patient_information.patient_details.name"
AI_CONTEXT = "patient_notes.conditions_researched_or_ai_suggested"
CLINICIAN = "objective.vitals.temperature"


def fact(id, *, category="symptom", subject="self", asserted_by="patient", **attributes):
    return ClinicalFact(
        id=id, category=category, name="rash", attributes=attributes, negated=False,
        subject=subject, asserted_by=asserted_by, certainty="confirmed", reported_at=None,
        evidence=[{"chat_id": "chat", "message_id": id, "quote": f"Report {id}"}],
    )


def question(id, *fields):
    return FollowUpQuestion(
        id=id, kind="form_filling", text="Can you clarify?", answer_type="free_text",
        target_field_ids=list(fields), clinical_rationale="Intake field",
        evidence_snippets=[], sources=[], priority=1,
    )


def message(id, text, *, role="user"):
    return SourceMessage(
        id=id, chat_id="follow-up", chat_title="", role=role, source="uptake",
        timestamp=None, text=text,
    )


def verdict(i, s, e):
    return str(i), {"s": s, "e": e}


def test_missing_and_irrelevant_facts_skip_model(monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("Missing fields should never reach the specificity model")

    monkeypatch.setattr(llm, "complete", fail)
    gaps = run_completeness(CompletenessInput(facts=[
        fact("unmapped"),
        fact("blank-onset", onset=" "),
        fact("other", subject="other", onset="May"),
    ]))
    assert [gap.field_id for gap in gaps] == list(load_intake_form().target_fields)
    assert all(gap.reason == "missing" and not gap.current_evidence for gap in gaps)


def test_specificity_retains_mapped_fact_and_answer_quotes(monkeypatch):
    def complete(agent, request, output, **kwargs):
        assert agent == "completeness"
        assert output is MappedSpecificityResult
        assert kwargs["prompt_name"] == "completeness_scope"
        assert kwargs["strict_tool"] is True
        shape = llm.transform_schema(kwargs["tool_schema"])["properties"]["fields"]
        assert shape["required"] == ["0", "1", "2"]
        assert shape["additionalProperties"] is False
        assert shape["properties"] == dict.fromkeys(shape["required"], {"$ref": "#/$defs/MappedVerdict"})
        fields = {field.field_id: field for field in request.fields}
        assert fields.keys() == {HPI, FAMILY, NAME}
        assert fields[HPI].facts[0].mapping_key == "symptom.onset"
        assert fields[FAMILY].facts[0].fact.subject == "family:mother"
        assert fields[NAME].answers[0].evidence.quote == "People call me J."
        evidence = {item.quote: item.index for item in request.evidence}
        return output(fields=dict([
            verdict(fields[NAME].index, 2, [evidence["People call me J."]]),
            verdict(fields[FAMILY].index, 1, [evidence["Report relative"]]),
            verdict(fields[HPI].index, 2, [evidence["Report early"]]),
        ]))

    monkeypatch.setattr(llm, "complete", complete)
    gaps = {
        gap.field_id: gap for gap in run_completeness(CompletenessInput(
            facts=[fact("early", onset="a while ago"), fact("relative", category="family_history", subject="family:mother")],
            questions=[question("name", NAME, CLINICIAN)],
            answers=[Answer(question_id="name", message_id="nickname", value="J")],
            messages=[message("nickname", "People call me J.")],
        ))
    }
    assert FAMILY not in gaps and CLINICIAN not in gaps
    assert gaps[HPI].reason == gaps[NAME].reason == "vague"
    assert [item.quote for item in gaps[HPI].current_evidence] == ["Report early"]
    assert gaps[NAME].current_evidence[0].chat_id == "follow-up"


@pytest.mark.parametrize("status", ["dont_know", "prefer_not_to_say", "not_applicable"])
def test_reconciled_contradiction_and_terminal_answer_skip_model(monkeypatch, status):
    def fail(*args, **kwargs):
        pytest.fail("Resolved terminal answers and known contradictions need no model call")

    monkeypatch.setattr(llm, "complete", fail)
    input = CompletenessInput(
        facts=[fact("first", onset="May"), fact("second", onset="January")],
        contradictions=[("first", "second")],
    )
    gap = next(gap for gap in run_completeness(input) if gap.field_id == HPI)
    assert gap.reason == "contradictory"
    assert [item.message_id for item in gap.current_evidence] == ["first", "second"]
    input.questions = [question("onset", HPI, NAME)]
    input.messages = [message("terminal", "I can't answer that.")]
    input.answers = [Answer(question_id="onset", message_id="terminal", status=status)]
    gaps = {gap.field_id: gap for gap in run_completeness(input)}
    assert gaps[NAME].reason == "missing"
    assert gaps[HPI].reason == "contradictory"
    assert gaps[NAME].terminal_answer_status == gaps[HPI].terminal_answer_status == status
    assert gaps[NAME].current_evidence[0].quote == "I can't answer that."
    askable = {gap.field_id for gap in gaps.values() if gap.terminal_answer_status is None}
    assert askable.isdisjoint({HPI, NAME})


@pytest.mark.parametrize("ids", [[], [0, 1], [-1], [1]])
def test_rejects_incomplete_extra_or_unknown_model_fields(monkeypatch, ids):
    monkeypatch.setattr(llm, "complete", lambda *args, **kwargs: MappedSpecificityResult(
        fields=dict([verdict(index, 1, [0]) for index in ids])
    ))
    with pytest.raises(llm.CompletionError, match="each submitted field exactly once"):
        run_completeness(CompletenessInput(facts=[fact("early", onset="May")]))


def test_exact_agreement_penalizes_wrong_reason_and_unlabeled_ids(tmp_path, monkeypatch):
    (tmp_path / "patient.json").write_text(json.dumps({"fields": {
        HPI: {"expected": "gap", "reason": "vague"},
        FAMILY: {"expected": "known", "reason": None},
        NAME: {"expected": "gap", "reason": "missing", "answer_status": "prefer_not_to_say"},
    }}))
    monkeypatch.setattr(llm, "complete", lambda *args, **kwargs: pytest.fail("Unexpected model call"))
    gaps = run_completeness(CompletenessInput(
        facts=[], questions=[question("name", NAME)],
        messages=[message("terminal", "I prefer not to say.")],
        answers=[Answer(question_id="name", message_id="terminal", status="prefer_not_to_say")],
    ))
    terminal_gap = next(gap for gap in gaps if gap.field_id == NAME)
    predicted = [
        Gap(field_id=HPI, reason="missing", current_evidence=[]),
        terminal_gap,
        Gap(field_id=CLINICIAN, reason="missing", current_evidence=[]),
    ]
    assert score_completeness({"patient": predicted}, tmp_path) == {
        "completeness_agreement": 0.5, "completeness_samples": 4,
    }
    with pytest.raises(ValueError, match="every labeled patient"):
        score_completeness({}, tmp_path)


def test_contradiction_only_marks_fields_mapped_to_conflicting_attribute(tmp_path, monkeypatch):
    mapping = tmp_path / "map.yaml"
    mapping.write_text(f"symptom:\n  - {NAME}\nsymptom.onset:\n  - {HPI}\n")

    def complete(agent, request, output, **kwargs):
        assert [field.field_id for field in request.fields] == [NAME]
        return output(fields=dict([verdict(request.fields[0].index, 2, [0])]))

    monkeypatch.setattr(llm, "complete", complete)
    gaps = {gap.field_id: gap for gap in run_completeness(CompletenessInput(
        facts=[fact("first", onset="May"), fact("second", onset="January")],
        contradictions=[("first", "second")],
    ), map_path=mapping)}
    assert gaps[NAME].reason == "vague"
    assert gaps[HPI].reason == "contradictory"


@pytest.mark.parametrize(("field_id", "evidence_ids", "known"), [
    (NAME, [0], True),
    (NAME, [-1], False),
    (NAME, [100], False),
    (NAME, [0, 100], False),
    (NAME, [0, 0], False),
    (NAME, [1], False),
    (AI_CONTEXT, [2], True),
])
def test_transcript_uses_literal_role_checked_quotes(monkeypatch, field_id, evidence_ids, known):
    def complete(agent, request, output, **kwargs):
        assert {field.field_id for field in request.fields} == load_intake_form().target_fields.keys()
        assert [(item.quote, item.role) for item in request.evidence] == [
            ("My name is Jane.", "user"), ("Your name is Jane.", "assistant"), ("Consider eczema.", "assistant"),
        ]
        return output(fields=dict([
            verdict(field.index, 1, evidence_ids) if field.field_id == field_id else verdict(field.index, 0, [])
            for field in request.fields
        ]))

    monkeypatch.setattr(llm, "complete", complete)
    evidence = {}
    gaps = run_completeness(CompletenessInput(facts=[], transcript=[
        message("patient", "My name is Jane."),
        message("assistant", "Your name is Jane. Consider eczema.", role="assistant"),
    ]), sufficient_evidence=evidence)
    assert (field_id not in {gap.field_id for gap in gaps}) is known
    if known:
        assert evidence[field_id][0].quote == ("My name is Jane." if field_id == NAME else "Consider eczema.")
    else:
        assert field_id not in evidence


def test_bad_answer_reference_does_not_discard_valid_answers(monkeypatch):
    def complete(agent, request, output, **kwargs):
        assert [field.field_id for field in request.fields] == [NAME]
        assert len(request.fields[0].answers) == 1
        return output(fields=dict([verdict(request.fields[0].index, 1, [0])]))

    monkeypatch.setattr(llm, "complete", complete)
    gaps = run_completeness(CompletenessInput(
        facts=[], questions=[question("name", NAME)],
        messages=[message("good", "My name is Jane."), message("bad", "Jane.", role="assistant")],
        answers=[
            Answer(question_id="unknown", message_id="good", value="Jane"),
            Answer(question_id="name", message_id="bad", value="Jane"),
            Answer(question_id="name", message_id="good", value="Jane"),
        ],
    ))
    assert NAME not in {gap.field_id for gap in gaps}


def test_real_answer_after_opt_out_is_scored(monkeypatch):
    def complete(agent, request, output, **kwargs):
        field, = request.fields
        answer, = field.answers
        assert field.field_id == NAME
        assert answer.evidence.quote == "A later answer"
        return output(fields=dict([verdict(field.index, 2, [0])]))

    monkeypatch.setattr(llm, "complete", complete)
    gaps = run_completeness(CompletenessInput(
        facts=[], questions=[question("name", NAME)],
        messages=[message("first", "Prefer not to say"), message("later", "A later answer")],
        answers=[
            Answer(question_id="name", message_id="first", status="prefer_not_to_say"),
            Answer(question_id="name", message_id="later", value="A later answer"),
        ],
    ))
    gap = next(gap for gap in gaps if gap.field_id == NAME)
    assert gap.reason == "vague"
    assert gap.terminal_answer_status is None
    assert [evidence.message_id for evidence in gap.current_evidence] == ["later"]



def test_completeness_replays_exact_legacy_key(tmp_path, monkeypatch):
    detail = fact("early", onset="May")
    request = SpecificityInput(
        fields=[FieldCandidates(field_id=HPI, facts=[MappedFact(mapping_key="symptom.onset", fact=detail)], answers=[])],
        transcript=[],
    )
    prompt = (llm.ROOT / "prompts" / "completeness.md").read_text(encoding="utf-8")
    key = llm._replay_key(
        "completeness", llm._hash(prompt), llm._hash(llm._json(request.model_dump(mode="json"))),
        SpecificityResult.model_json_schema(),
    )
    (tmp_path / f"{key}.json").write_text(json.dumps({
        "model": "synthetic", "output": {"fields": [{"field_id": HPI, "status": "sufficient"}]},
    }), encoding="utf-8")
    monkeypatch.setattr(llm, "Anthropic", lambda **kwargs: pytest.fail("Legacy replay must stay offline"))
    evidence = {}

    gaps = run_completeness(CompletenessInput(facts=[detail]), replay=tmp_path, sufficient_evidence=evidence)

    assert HPI not in {gap.field_id for gap in gaps}
    assert evidence == {HPI: []}


def test_indexed_verdict_cannot_borrow_another_fields_direct_answer(monkeypatch):
    def complete(agent, request, output, **kwargs):
        answer, = [item for item in request.evidence if item.quote == "My name is Jane."]
        assert answer.role == "user"
        return output(fields=dict([verdict(field.index, 1, [answer.index]) for field in request.fields]))

    monkeypatch.setattr(llm, "complete", complete)
    evidence = {}
    gaps = run_completeness(CompletenessInput(
        facts=[fact("onset", onset="about a month ago")],
        questions=[question("name", NAME)],
        answers=[Answer(question_id="name", message_id="name-answer", value="Jane")],
        messages=[message("name-answer", "My name is Jane.")],
    ), sufficient_evidence=evidence)

    assert list(evidence) == [NAME]
    assert evidence[NAME][0].quote == "My name is Jane."
    gap = next(item for item in gaps if item.field_id == HPI)
    assert gap.reason == "missing"
    assert [item.quote for item in gap.current_evidence] == ["Report onset"]


@pytest.mark.parametrize(("ids", "reason"), [([0, 1], "contradictory"), ([0, 99], "missing")])
def test_indexed_contradiction_requires_valid_references(monkeypatch, ids, reason):
    def complete(agent, request, output, **kwargs):
        return output(fields=dict([
            verdict(field.index, 3, ids) if field.field_id == HPI else verdict(field.index, 0, [])
            for field in request.fields
        ]))

    monkeypatch.setattr(llm, "complete", complete)
    transcript = [message("early", "This rash started last year."), message("late", "This same rash started today.")]
    gap = next(item for item in run_completeness(CompletenessInput(
        facts=[], transcript=transcript,
    )) if item.field_id == HPI)

    assert gap.reason == reason
    expected = transcript if reason == "contradictory" else transcript[:1]
    assert [item.quote for item in gap.current_evidence] == [item.text for item in expected]



@pytest.mark.parametrize(("prompt_name", "output_type", "fields"), [
    ("completeness_indexed", IndexedSpecificityResult, [{"i": 0, "s": 1, "e": [0]}]),
    ("completeness_map", MappedSpecificityResult, {"0": {"s": 1, "e": [0]}}),
    ("completeness_scope", MappedSpecificityResult, {"0": {"s": 1, "e": [0]}}),
])
@pytest.mark.parametrize(("field_id", "mapping_key"), [
    (HPI, "symptom.onset"), ("patient_notes.patient_reported_measurements_and_results", "reported_result"),
])
def test_completeness_replays_exact_indexed_key(tmp_path, monkeypatch, prompt_name, output_type, fields, field_id, mapping_key):
    detail = fact("early", onset="May") if field_id == HPI else fact("early", category="reported_result")
    request = IndexedSpecificityInput(
        fields=[IndexedField(
            index=0, field_id=field_id, facts=[MappedFact(mapping_key=mapping_key, fact=detail)], answers=[],
        )],
        evidence=[IndexedEvidence(index=0, quote="Report early", role="user", timestamp=None)],
    )
    prompt = (llm.ROOT / "prompts" / f"{prompt_name}.md").read_text(encoding="utf-8")
    key = llm._replay_key(
        "completeness", llm._hash(prompt), llm._hash(llm._json(request.model_dump(mode="json"))),
        output_type.model_json_schema(),
    )
    (tmp_path / f"{key}.json").write_text(json.dumps({
        "model": "synthetic", "output": {"fields": fields},
    }), encoding="utf-8")
    monkeypatch.setattr(llm, "Anthropic", lambda **kwargs: pytest.fail("Indexed replay must stay offline"))
    evidence = {}

    gaps = run_completeness(CompletenessInput(facts=[detail]), replay=tmp_path, sufficient_evidence=evidence)

    assert field_id not in {gap.field_id for gap in gaps}
    assert evidence == {field_id: detail.evidence}


@pytest.mark.parametrize("asked", ["Did your wrist itch today?", "Was your wrist free of itching today?"])
def test_polar_question_is_context_but_only_patient_reply_is_citable(monkeypatch, asked):
    def complete(agent, request, output, **options):
        assert request.question_wording_for_answer_context_only == {"wrist": asked}
        assert [(item.quote, item.role) for item in request.evidence] == [("No", "user")]
        field, = request.fields
        assert field.answers[0].answer.value is False
        return output(fields=dict([verdict(field.index, 1, [0])]))

    monkeypatch.setattr(llm, "complete", complete)
    q = question("wrist", HPI).model_copy(update={"answer_type": "yes_no", "text": asked})
    evidence = {}
    run_completeness(CompletenessInput(
        facts=[], questions=[q], answers=[Answer(question_id=q.id, message_id="reply", value=False)],
        messages=[message("reply", "No")],
    ), sufficient_evidence=evidence)
    assert [cite.quote for cite in evidence[HPI]] == ["No"]


@pytest.mark.parametrize(("sources", "selected", "joined"), [
    ([("a", "It itches. \n  It hurts. It stopped.")], ["It hurts.", "It itches.", "It stopped."],
     ["It itches. \n  It hurts. It stopped."]),
    ([("a", "It itches. No pain. It stopped.")], ["It itches.", "It stopped."], []),
    ([("a", "It itches. It hurts. It itches.")], ["It itches.", "It hurts."], []),
    ([("a", "It itches."), ("b", "It hurts.")], ["It itches.", "It hurts."], []),
])
def test_extend_only_unambiguous_neighboring_patient_citations(monkeypatch, sources, selected, joined):
    def complete(agent, request, output, **options):
        assert not hasattr(request, "question_wording_for_answer_context_only")
        ids = {item.quote: item.index for item in request.evidence}
        return output(fields=dict([
            verdict(field.index, 1, [ids[quote] for quote in selected]) if field.field_id == HPI
            else verdict(field.index, 0, []) for field in request.fields
        ]))
    monkeypatch.setattr(llm, "complete", complete)
    evidence = {}
    run_completeness(CompletenessInput(facts=[], transcript=[message(key, text) for key, text in sources]),
                     sufficient_evidence=evidence)
    assert [cite.quote for cite in evidence[HPI]] == selected + joined


@pytest.mark.parametrize(("prompt_name", "with_wording"), [
    ("completeness_map", False), ("completeness_scope", False), ("completeness_scope", True),
])
@pytest.mark.parametrize("field_id", [HPI, "patient_notes.patient_reported_measurements_and_results"])
def test_replay_uses_original_interactive_payload(tmp_path, monkeypatch, prompt_name, with_wording, field_id):
    q = question("wrist", field_id)
    answer = Answer(question_id=q.id, message_id="reply", value="No")
    request = CompletenessInput(facts=[], questions=[q], answers=[answer], messages=[message("reply", "No")])
    field = IndexedField(index=0, field_id=field_id, facts=[], answers=[
        {"answer": answer, "evidence": {"chat_id": "follow-up", "message_id": "reply", "quote": "No"}},
    ])
    original = IndexedSpecificityInput(fields=[field], evidence=[
        IndexedEvidence(index=0, quote="No", role="user", timestamp=None),
    ])
    if with_wording:
        original = AnsweredSpecificityInput(**original.model_dump(), question_wording_for_answer_context_only={q.id: q.text})
    prompt = (llm.ROOT / "prompts" / f"{prompt_name}.md").read_text()
    key = llm._replay_key("completeness", llm._hash(prompt), llm._hash(llm._json(original.model_dump(mode="json"))),
                          MappedSpecificityResult.model_json_schema())
    (tmp_path / f"{key}.json").write_text(json.dumps({"model": "synthetic", "output": {"fields": {
        "0": {"s": 1, "e": [0]},
    }}}))
    monkeypatch.setattr(llm, "Anthropic", lambda **_: pytest.fail("Replay called a provider"))
    evidence = {}
    run_completeness(request, replay=tmp_path, sufficient_evidence=evidence)
    assert [cite.quote for cite in evidence[field_id]] == ["No"]


@pytest.mark.parametrize(("text", "basis", "item", "value", "supported"), [
    ("I counted eight raised spots this morning.", "quantity", "raised spots", "eight", True),
    ("My thermometer read 38.1 C.", "quantity", "thermometer", "38.1 C", True),
    ("The throat culture grew normal flora.", "named_test_result", "throat culture", "normal flora", True),
    ("The ECG test showed regular rhythm.", "named_test_result", "ECG", "regular", True),
    ("My exercise habits are regular.", "named_test_result", "exercise habits", "regular", False),
    ("My exercise routine is three times a week.", "quantity", "exercise routine", "three", False),
    ("The temperature reading was 138 degrees.", "quantity", "temperature", "38", False),
    ("I walk three times a week.", "quantity", "walk", "three", False),
    ("I shower twice a day.", "quantity", "shower", "twice a day", False),
    ("My diary shows my visits are regular.", "named_test_result", "visits", "regular", False),
    ("The monitor detected skipped beats twice a day.", "quantity", "skipped beats", "twice", True),
    ("I counted three new blisters a week.", "quantity", "new blisters", "three", True),
    ("I usually walk after lunch.", "quantity", "walk", "usually", False),
    ("The clinic ordered a throat culture.", "named_test_result", "throat culture", "normal flora", False),
])
def test_measurements_require_a_cited_item_and_observed_value(monkeypatch, text, basis, item, value, supported):
    field_id = "patient_notes.patient_reported_measurements_and_results"

    def complete(agent, request, output, **kwargs):
        assert kwargs["prompt_name"] == "completeness_measurements"
        shape = llm.transform_schema(kwargs["tool_schema"])["properties"]["fields"]["properties"]
        fields = {}
        for field in request.fields:
            key = str(field.index)
            if field.field_id == field_id:
                assert shape[key]["$ref"].endswith("/MeasurementVerdict")
                fields[key] = {"s": 1, "e": [0, 1], "basis": basis, "item": item, "value": value}
            elif field.field_id == HPI:
                assert shape[key]["$ref"].endswith("/MappedVerdict")
                fields[key] = {"s": 1, "e": [0]}
            else:
                fields[key] = {"s": 0, "e": []}
        return output(fields=fields)
    monkeypatch.setattr(llm, "complete", complete)
    evidence = {}
    gaps = run_completeness(CompletenessInput(facts=[], transcript=[
        message("observation", text), message("other", "My visits have been regular."),
    ]), sufficient_evidence=evidence)
    assert (field_id not in {gap.field_id for gap in gaps}) is supported
    assert [cite.quote for cite in evidence.get(field_id, [])] == ([text] if supported else [])
    assert [cite.quote for cite in evidence[HPI]] == [text]


def test_direct_measurement_value_uses_linked_question_for_item_only(monkeypatch):
    field_id = "patient_notes.patient_reported_measurements_and_results"
    q = question("reading", field_id).model_copy(update={"text": "What was the thermometer reading?"})

    def complete(agent, request, output, **kwargs):
        assert kwargs["prompt_name"] == "completeness_measurements"
        assert request.question_wording_for_answer_context_only == {q.id: q.text}
        assert [e.quote for e in request.evidence] == ["37.4"]
        return output(fields={"0": {"s": 1, "e": [0], "basis": "quantity", "item": "thermometer", "value": "37.4"}})
    monkeypatch.setattr(llm, "complete", complete)
    evidence = {}
    run_completeness(CompletenessInput(facts=[], questions=[q],
                     answers=[Answer(question_id=q.id, message_id="reply", value="37.4")],
                     messages=[message("reply", "37.4")]), sufficient_evidence=evidence)
    assert [cite.quote for cite in evidence[field_id]] == ["37.4"]


@pytest.mark.parametrize(("separate", "role"), [(False, "user"), (True, "user"), (True, "assistant")])
def test_measurement_anchors_in_adjacent_patient_sentences(monkeypatch, separate, role):
    field_id = "patient_notes.patient_reported_measurements_and_results"
    first, second = "I checked my glucose.", "The reading was 91."
    transcript = [message("a", first, role=role), message("b", second)] if separate else [message("a", first + " " + second)]

    def complete(agent, request, output, **options):
        return output(fields={
            str(field.index): ({"s": 1, "e": [0, 1], "basis": "quantity", "item": "glucose", "value": "91"}
                               if field.field_id == field_id else {"s": 0, "e": []})
            for field in request.fields
        })

    monkeypatch.setattr(llm, "complete", complete)
    evidence = {}
    run_completeness(CompletenessInput(facts=[], transcript=transcript), sufficient_evidence=evidence)
    assert [item.quote for item in evidence.get(field_id, [])] == ([] if separate else [transcript[0].text])

@pytest.mark.parametrize(("category", "attributes", "name", "text", "item", "value", "same_source", "supported"), [
    ("self_reported_measurement", {}, "pulse rate at rest", "My watch showed 72 bpm.", "pulse rate", "72 bpm", True, True),
    ("self_reported_measurement", {}, "pulse rate at rest", "My watch showed 72 bpm.", "pulse rate", "72 bpm", False, False),
    ("self_reported_measurement", {}, "pulse rate at rest", "My watch showed 72 bpm.", "pulse rate", "70 bpm", True, False),
    ("symptom", {"severity_0_10": 3}, "headache", "I rate my headache 3/10.", "headache", "3/10", True, False),
    ("symptom", {"timing": "twice a day"}, "ringing", "I hear ringing twice a day.", "ringing", "twice", True, True),
    ("symptom", {"timing": "twice a day"}, "ringing", "I shower twice a day.", "shower", "twice", False, False),
    ("symptom", {"duration": "3 weeks"}, "stiffness", "My stiffness lasted 3 weeks.", "stiffness", "3 weeks", True, False),
    ("medication", {"dose": "20 mg"}, "tablet", "I take a 20 mg tablet.", "tablet", "20 mg", True, False),
])
def test_measurement_scope_uses_attributed_facts_with_same_source_only(
    monkeypatch, category, attributes, name, text, item, value, same_source, supported,
):
    field_id = "patient_notes.patient_reported_measurements_and_results"
    source = message("observed", text)
    other = message("unrelated", "A different observation.")
    ref = source if same_source else other
    detail = fact("clinical", category=category, **attributes).model_copy(update={"name": name})
    detail.evidence = [detail.evidence[0].model_copy(update={"message_id": ref.id, "chat_id": ref.chat_id, "quote": ref.text})]

    def complete(agent, request, output, **options):
        quote_id = next(c.index for c in request.evidence if c.quote == text)
        return output(fields={
            str(field.index): ({"s": 1, "e": [quote_id], "basis": "quantity", "item": item, "value": value}
                               if field.field_id == field_id else {"s": 0, "e": []})
            for field in request.fields
        })

    monkeypatch.setattr(llm, "complete", complete)
    evidence = {}
    run_completeness(CompletenessInput(facts=[detail], transcript=[source, other]), sufficient_evidence=evidence)
    assert [c.quote for c in evidence.get(field_id, [])] == ([text] if supported else [])


def test_measurement_prompt_preserves_the_general_field_rules():
    base = (llm.ROOT / "prompts/completeness_scope.md").read_text()
    current = (llm.ROOT / "prompts/completeness_measurements.md").read_text()
    shared_rules = base[base.index("Include every supplied field index"):base.index("For every non-missing verdict")]
    assert shared_rules in current
    assert current[current.index("Clinical details require"):] == base[base.index("Clinical details require"):]
