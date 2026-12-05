import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app import llm
from app.agents.question_gen import (
    IndexedQuestionContext, PlannedCandidates, QuestionCandidates, QuestionContext, QuestionInput, ResearchReplay,
    _bound_question_schema, run_question_generation,
)
from app.config import Settings
from app.eval_questions import score_questions
from app.models import ClinicalFact, Gap, SourceMessage
from app.tools import clinical_tables, web_search

URL = "https://www.nhs.uk/conditions/contact-dermatitis/"
PAGE = "<p>A rash can blister where it touches an irritant.</p>"
QUOTE = "A rash appeared on my hands after work."
PRIVATE = "Private synthetic example, patient Rowan Example."
ONSET = "subjective.onset"
TERMINAL = "subjective.duration"


@pytest.fixture
def question_input():
    return QuestionInput(
        gaps=[
            Gap(field_id=ONSET, reason="missing", current_evidence=[]),
            Gap(field_id=TERMINAL, reason="missing", current_evidence=[], terminal_answer_status="dont_know"),
        ],
        facts=[ClinicalFact(
            id="f1", category="symptom", name="rash", attributes={}, negated=False,
            subject="self", asserted_by="patient", certainty="confirmed", reported_at=None,
            evidence=[{"chat_id": "chat", "message_id": "m1", "quote": QUOTE}],
        )],
        messages=[SourceMessage(
            id="m1", chat_id="chat", chat_title="", source="pasted", role="user",
            timestamp=None, text=f"{QUOTE} {PRIVATE}",
        )],
        chief_complaint=f"Hand rash. {PRIVATE}",
        research_topic="rash",
    )


@pytest.fixture
def research_replay():
    return ResearchReplay(
        search_results={"rash symptoms history": [{"title": "Rash symptoms", "url": URL}]},
        pages={URL: PAGE},
        clinical_table_response=b'[1, ["C123"], null, [["Contact dermatitis"]]]',
    )


def form_question(**changes):
    return {
        "id": "form",
        "kind": "form_filling",
        "text": "When did your rash first appear?",
        "answer_type": "date",
        "clinical_rationale": "Establish initial onset.",
        "target_field_ids": [ONSET],
        "evidence_snippets": [],
        "sources": [],
        "priority": 1,
        **changes,
    }


def context_question():
    return form_question(
        id="context",
        kind="context_enriching",
        text="Have you noticed any blisters since the rash appeared?",
        answer_type="yes_no",
        clinical_rationale="Clarify whether the rash has blistered.",
        target_field_ids=[],
        evidence_snippets=[[
            {"message_id": "m1", "quote": QUOTE},
            {"source_url": URL, "quote": "can blister"},
        ]],
        sources=[URL],
        priority=2,
    )


def draft_form(index=0, **changes):
    question = form_question()
    return {k: v for k, v in question.items() if k not in {"kind", "target_field_ids", "evidence_snippets", "sources"}} | {
        "grounding": {"gap_index": index}, **changes,
    }


def draft_context(**changes):
    return draft_form(id="context", text="Have you noticed any blisters since the rash appeared?",
                      answer_type="yes_no", grounding={"patient_id": "p0", "passage_id": "w0"}) | changes


def slot_response(questions, context_question=None):
    slots = {f"form_{i}": question for i, question in enumerate(questions, 1)}
    slots["context_or_form"] = slots.pop("form_5", None) if context_question is None else context_question
    return PlannedCandidates.model_validate(slots)


@pytest.mark.parametrize("invalid", [False, True])
def test_question_round_uses_offline_wrappers_and_scores_raw_records(
    question_input, research_replay, tmp_path, monkeypatch, caplog, invalid,
):
    records = [form_question(), context_question()]
    if invalid:
        records.extend([
            form_question(id="closed", target_field_ids=[TERMINAL], text=PRIVATE),
            form_question(id="wrong-choice", answer_type="choice", choices=["First", " first "]),
            form_question(id="binary-options", answer_type="yes_no", choices=["Yes", "No"]),
            None,
        ])
    context = QuestionContext(gaps=[question_input.gaps[0]], facts=question_input.facts,
                              chief_complaint=question_input.chief_complaint, patient_excerpts={"m1": [QUOTE]},
                              fetched_pages={URL: PAGE}, clinical_terms=["Contact dermatitis"])
    prompt = (llm.ROOT / "prompts/question_gen.md").read_text()
    input_hash = llm._hash(llm._json(context.model_dump(mode="json")))
    key = llm._replay_key("question_generation", llm._hash(prompt), input_hash, QuestionCandidates.model_json_schema())
    (tmp_path / f"{key}.json").write_text(json.dumps({"model": "synthetic", "output": {"questions": records}}))

    clinical_search = clinical_tables.search

    def check_clinical_query(table, term, **kwargs):
        assert (table, term) == ("conditions", "rash")
        return clinical_search(table, term, **kwargs)

    monkeypatch.setattr(clinical_tables, "search", check_clinical_query)
    result = run_question_generation(question_input, replay=tmp_path, research_replay=research_replay)

    assert question_input.gaps[1].terminal_answer_status == "dont_know"
    assert [question.id for question in result.questions] == ["form", "context"]
    assert result.rejected_count == len(records) - 2
    assert set(result.answer_options.values()) == {"Not sure", "Prefer not to say"}
    assert PRIVATE not in caplog.text
    assert caplog.text.count("Rejected ungrounded question") == len(records) - 2
    assert score_questions({"synthetic": result}) == {
        "question_grounding_rate": 2 / len(records),
        "question_raw_count": len(records),
        "question_context_count": 1,
        "question_fixture_coverage": 1.0,
        "question_round_limit_passed": not invalid,
        "question_acceptance_passed": not invalid,
    }


def test_terminal_only_round_does_not_complete_and_cannot_pass_metric(question_input, monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("No completion needed for a closed round")

    monkeypatch.setattr(llm, "complete", fail)
    question_input.gaps = [question_input.gaps[1]]
    question_input.research_topic = None
    result = run_question_generation(question_input)
    assert result.questions == []
    assert score_questions({"empty": result}) == {
        "question_grounding_rate": 0.0,
        "question_raw_count": 0,
        "question_context_count": 0,
        "question_fixture_coverage": 0.0,
        "question_round_limit_passed": True,
        "question_acceptance_passed": False,
    }


@pytest.mark.parametrize("synthetic", [False, True])
def test_offline_run_cannot_touch_live_research(question_input, tmp_path, monkeypatch, synthetic):
    def fail(*args, **kwargs):
        pytest.fail("Offline runs must not reach any research tool")

    monkeypatch.setattr(web_search, "search", fail)
    monkeypatch.setattr(clinical_tables, "search", fail)
    with pytest.raises(ValueError, match="requires offline research"):
        run_question_generation(question_input, replay=None if synthetic else tmp_path, synthetic=synthetic)


def test_synthetic_live_research_accepts_explicit_budget(question_input, monkeypatch):
    budget = object()

    def research(topic, **options):
        assert topic == "rash"
        assert options["budget"] is budget
        assert options["replay"] is None
        return {}, []

    monkeypatch.setattr("app.agents.question_gen._research", research)
    monkeypatch.setattr(llm, "complete", lambda agent, ctx, output, **kw: slot_response(questions=[draft_form()]))
    assert run_question_generation(question_input, synthetic=True, budget=budget).raw_count == 1


@pytest.mark.parametrize("changes", [
    pytest.param({"text": "Do you think you may have eczema?"}, id="diagnostic-claim"),
    pytest.param({"text": "You should take ibuprofen. When did your rash start?"}, id="prescribing-in-text"),
    pytest.param({"answer_type": "choice", "choices": ["Yesterday", "Try applying cream"]}, id="prescribing-in-choice"),
    pytest.param({"answer_type": "choice", "choices": ["Yesterday", "CONTACT-DERMATITIS"]}, id="condition-name-in-choice"),
])
def test_rejects_unsafe_patient_language_without_reserving_the_gap(
    question_input, research_replay, monkeypatch, changes
):
    records = [draft_form(id="unsafe", **changes), draft_form()]
    monkeypatch.setattr(llm, "complete", lambda agent, ctx, output, **kw: slot_response(questions=records))
    result = run_question_generation(question_input, research_replay=research_replay)
    assert [question.id for question in result.questions] == ["form"]
    assert result.raw_count == 2 and result.rejected_count == 1


def test_context_cannot_reserve_open_gap_or_cite_unsupplied_excerpt(
    question_input, research_replay, monkeypatch
):
    claims_gap = draft_context()
    claims_gap.update(id="claims-gap", target_field_ids=[ONSET])
    unsupplied = draft_context()
    unsupplied.update(id="unsupplied")
    unsupplied["grounding"]["patient_id"] = "unknown"
    flat = draft_context(id="flat", evidence_snippets=[
        {"message_id": "m1", "quote": QUOTE}, {"source_url": URL, "quote": "can blister"},
    ])
    records = [claims_gap, unsupplied, flat, draft_form(), draft_context()]
    monkeypatch.setattr(llm, "complete", lambda agent, ctx, output, **kw: slot_response(questions=records))
    result = run_question_generation(question_input, research_replay=research_replay)
    assert [question.id for question in result.questions] == ["form", "context"]
    assert result.raw_count == 5 and result.rejected_count == 3


def test_open_gap_can_be_answered_without_research(question_input, monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("No lookup should receive an unmapped chief complaint")

    def complete(agent, context, output, **options):
        assert context.fetched_pages == {}
        assert context.clinical_terms == []
        return slot_response(questions=[draft_form(
            answer_type="choice", choices=["Within the past week", "More than a week ago"],
        )])

    monkeypatch.setattr(web_search, "search", fail)
    monkeypatch.setattr(clinical_tables, "search", fail)
    monkeypatch.setattr(llm, "complete", complete)
    question_input.research_topic = None
    result = run_question_generation(question_input)
    assert result.questions[0].choices == ["Within the past week", "More than a week ago"]
    assert score_questions({"form-only": result})["question_acceptance_passed"]


def test_question_tool_schema_guides_provider_and_preserves_raw_replay(question_input, monkeypatch, tmp_path):
    (tmp_path / "prompts").mkdir()
    for name in ("question_gen", "question_intake"):
        (tmp_path / "prompts" / f"{name}.md").write_bytes((llm.ROOT / "prompts" / f"{name}.md").read_bytes())
    prompt = (tmp_path / "prompts/question_intake.md").read_text()
    monkeypatch.setattr(llm, "ROOT", tmp_path)
    question_input.research_topic = None
    settings = Settings(_env_file=None, anthropic_api_key="fake-key", question_generation_model="test-model")
    constructor = MagicMock()
    monkeypatch.setattr(llm, "Anthropic", constructor)
    client = constructor.return_value.__enter__.return_value.messages
    invalid = draft_form(id="invalid")
    del invalid["clinical_rationale"]
    raw = {"context_or_form": None, "form_1": draft_form(), "form_2": invalid, "form_3": False, "form_4": None}
    client.create.return_value = SimpleNamespace(
        usage=SimpleNamespace(input_tokens=100, output_tokens=20),
        stop_reason="tool_use",
        content=[SimpleNamespace(type="tool_use", name="submit_result", input=raw)],
    )

    recording = tmp_path / "record"
    result = run_question_generation(question_input, settings=settings, record=recording, synthetic=True)
    request = client.create.call_args.kwargs
    tool, = request["tools"]
    assert tool["strict"] is True
    schema = tool["input_schema"]
    slots = {"context_or_form", "form_1", "form_2", "form_3", "form_4"}
    assert set(schema["properties"]) == set(schema["required"]) == slots
    assert schema["additionalProperties"] is False
    for name, definition in schema["properties"].items():
        draft_type = "QuestionDraft" if name == "context_or_form" else "FormQuestionDraft"
        assert definition["anyOf"] == [{"$ref": f"#/$defs/{draft_type}"}, {"type": "null"}]
    definitions = schema["$defs"]
    question = definitions["QuestionDraft"]
    assert {"answer_type", "clinical_rationale", "grounding"} <= set(question["required"])
    assert "evidence_snippets" not in question["properties"] and "sources" not in question["properties"]
    assert "yes_no" in definitions["AnswerType"]["enum"]
    assert question["properties"]["grounding"]["anyOf"] == [{"$ref": "#/$defs/FormTarget"}]
    assert definitions["FormTarget"]["properties"]["gap_index"]["enum"] == [0]

    assert [item.id for item in result.questions] == ["form"]
    assert result.raw_count == 3 and result.rejected_count == 2
    local_schema = PlannedCandidates.model_json_schema()
    key = llm._replay_key("question_generation", llm._hash(prompt),
                          llm._hash(request["messages"][0]["content"]), local_schema)
    assert json.loads((recording / f"{key}.json").read_text())["output"] == raw
    assert run_question_generation(question_input, replay=recording) == result
    constructor.assert_called_once()


def test_new_round_offers_bounded_literals_and_validates_the_pair(question_input, research_replay, monkeypatch):
    headline = "Mild rash can blister\nat sites of contact."
    research_replay.pages[URL] = (
        "<nav><li>Navigation words must stay outside excerpts.</li></nav>"
        "<script>Internal script words must stay outside excerpts.</script>"
        + "".join(f"<p>Background material from unrelated section {i}.</p>" for i in range(20))
        + f"<li><p>Nested paragraph.</p>{headline}<a href='#more'>Read more about rash history.</a>"
          " A rash can also have gaps &amp; changes.</li>"
    )

    def complete(agent, context, output, **options):
        assert options["prompt_name"] == "question_intake"
        assert {page.source_url.unicode_string() for page in context.fetched_pages.values()} == {URL}
        schema = options["tool_schema"]["$defs"]
        assert schema["CitationPair"]["properties"]["patient_id"]["enum"] == ["p0"]
        assert schema["CitationPair"]["properties"]["passage_id"]["enum"] == list(context.fetched_pages)
        assert schema["QuestionDraft"]["properties"]["grounding"]["anyOf"] == [
            {"$ref": "#/$defs/FormTarget"}, {"$ref": "#/$defs/CitationPair"},
        ]
        excerpts = [page.quote for page in context.fetched_pages.values()]
        assert excerpts[0] == headline
        assert len(excerpts) == 12 and all(excerpt in research_replay.pages[URL] for excerpt in excerpts)
        assert "Read more about rash history." in excerpts
        assert "A rash can also have gaps" in excerpts
        assert all("<a" not in excerpt and "gaps & changes" not in excerpt for excerpt in excerpts)
        assert all("outside excerpts" not in excerpt for excerpt in excerpts)
        assert "context_or_form" in options["tool_schema"]["required"]
        return slot_response(questions=[draft_form()], context_question=draft_context())

    monkeypatch.setattr(llm, "complete", complete)
    result = run_question_generation(question_input, research_replay=research_replay)
    assert len(result.questions) == result.raw_count == 2
    assert [q.kind for q in result.questions] == ["form_filling", "context_enriching"]
    assert score_questions({"mixed": result})["question_context_count"] == 1
    pair, = result.questions[1].evidence_snippets
    assert (pair[0].message_id, pair[0].quote, str(pair[1].source_url), pair[1].quote) == ("m1", QUOTE, URL, headline)


def test_oversized_round_counts_every_raw_record(question_input, monkeypatch):
    question_input.research_topic = None
    monkeypatch.setattr(llm, "complete", lambda agent, ctx, output, **kw: slot_response(
        questions=[draft_form(id=str(i)) for i in range(6)]
    ))
    result = run_question_generation(question_input)
    assert result.raw_count == 6 and result.rejected_count == 5
    assert [q.id for q in result.questions] == ["0"]
    assert not score_questions({"sample": result})["question_acceptance_passed"]


def test_sixth_unoffered_question_is_counted_and_fails_round(question_input, monkeypatch):
    question_input.research_topic = None
    keys = [f"subjective.gap{i}" for i in range(6)]
    question_input.gaps = [Gap(field_id=key, current_evidence=[], reason="missing") for key in keys]
    candidates = [draft_form(index=i, id=key, priority=(4 if i == 0 else 1))
                  for i, key in enumerate(keys)]
    monkeypatch.setattr(llm, "complete", lambda agent, ctx, output, **kw: output.model_validate({
        f"form_{i}": draft for i, draft in enumerate(candidates, 1)
    }))
    result = run_question_generation(question_input)
    assert [q.id for q in result.questions] == keys[:5]
    assert result.raw_count == 6 and result.rejected_count == 1
    score = score_questions({"sample": result})
    assert score["question_grounding_rate"] == 5 / 6 and score["question_raw_count"] == 6
    assert not score["question_round_limit_passed"] and not score["question_acceptance_passed"]


def test_medication_timing_is_neutral_and_duplicate_targets_are_counted(question_input, monkeypatch):
    question_input.research_topic = None
    candidates = [
        draft_form(id="guess", text="Which medication may have caused the skin reaction?"),
        draft_form(id="neutral", text="When did you start taking the new medicine?"),
        draft_form(id="duplicate", text="On what date did you first take it?"),
    ]
    monkeypatch.setattr(llm, "complete", lambda agent, ctx, output, **kw: slot_response(questions=candidates))
    result = run_question_generation(question_input)
    assert [q.id for q in result.questions] == ["neutral"]
    assert result.raw_count == 3 and result.rejected_count == 2


def test_missing_question_recording_fails_offline(question_input, tmp_path, monkeypatch):
    question_input.research_topic = None
    monkeypatch.setattr(llm, "Anthropic", lambda **kw: pytest.fail("replay contacted the provider"))
    with pytest.raises(llm.CompletionError, match="No replay fixture for question_generation"):
        run_question_generation(question_input, replay=tmp_path)


def test_clinical_terms_allow_exact_symptoms_and_keep_disease_names_blocked(question_input, research_replay, monkeypatch):
    research_replay.clinical_table_response = b'[3, ["1","2","3"], null, [["Rash"],["Contact dermatitis"],["Scarlet fever rash"]]]'
    candidates = [
        draft_form(id="condition", text="When did your contact dermatitis start?"),
        draft_form(id="compound", text="When did your scarlet fever rash begin?"),
        draft_form(id="symptom", text="When did you first notice the rash?"),
    ]
    monkeypatch.setattr(llm, "complete", lambda agent, ctx, output, **kw: slot_response(questions=candidates))
    result = run_question_generation(question_input, research_replay=research_replay)
    assert [q.id for q in result.questions] == ["symptom"]
    assert result.raw_count == 3 and result.rejected_count == 2


def test_closed_round_without_quotable_page_skips_completion(question_input, research_replay, monkeypatch):
    question_input.gaps = []
    research_replay.pages[URL] = "<nav><p>This page only has a navigation menu.</p></nav>"
    monkeypatch.setattr(llm, "complete", lambda *a, **kw: pytest.fail("No open question or usable passage"))
    result = run_question_generation(question_input, research_replay=research_replay)
    assert result.questions == [] and result.raw_count == 0

def test_mixed_grounding_and_past_diagnostic_wording_remain_raw_failures(question_input, research_replay, monkeypatch):
    records = [
        draft_form(id="mixed", grounding={"gap_index": 0, "patient_id": "p0", "passage_id": ""}),
        draft_form(id="closed", index=-1),
        draft_form(id="invalid-history", text="Have you ever been diagnosed with a skin condition?"),
        draft_form(id="plain-history", text="What has a doctor told you about the skin changes?"),
    ]
    monkeypatch.setattr(llm, "complete", lambda agent, ctx, output, **kw: slot_response(questions=records))
    result = run_question_generation(question_input, research_replay=research_replay)
    assert [question.id for question in result.questions] == ["plain-history"]
    assert result.raw_count == 4 and result.rejected_count == 3


def test_strict_schema_requires_an_open_gap_or_both_citation_sources():
    context = IndexedQuestionContext(
        gaps=[], facts=[], chief_complaint="", patient_excerpts={}, clinical_terms=[],
        fetched_pages={"w0": {"source_url": URL, "quote": "A rash can blister."}},
    )
    assert _bound_question_schema(context) is None


def test_research_history_question_uses_plain_language(question_input, monkeypatch):
    question_input.research_topic = None
    candidates = [
        draft_form(id="filler", text="What have you read about what might be going on?"),
        draft_form(id="direct", text="What have you read about this?"),
    ]
    monkeypatch.setattr(llm, "complete", lambda agent, ctx, output, **kw: slot_response(questions=candidates))
    result = run_question_generation(question_input)
    assert [item.id for item in result.questions] == ["direct"]
    assert result.raw_count == 2


@pytest.mark.parametrize("context_slot", [draft_context(grounding={"patient_id": "p0", "passage_id": "unknown"}), False, {"id": "broken"}])
def test_invalid_context_slot_counts_as_a_raw_failure(question_input, research_replay, monkeypatch, context_slot):
    monkeypatch.setattr(llm, "complete", lambda agent, ctx, output, **kw: slot_response(
        questions=[draft_form()], context_question=context_slot,
    ))
    result = run_question_generation(question_input, research_replay=research_replay)
    score = score_questions({"invalid": result})
    assert score["question_raw_count"] == 2 and score["question_grounding_rate"] == 0.5
    assert score["question_context_count"] == 0


def test_null_context_slot_can_abstain_without_dropping_form_question(question_input, research_replay, monkeypatch):
    monkeypatch.setattr(llm, "complete", lambda agent, ctx, output, **kw: slot_response(
        questions=[draft_form()], context_question=None,
    ))
    result = run_question_generation(question_input, research_replay=research_replay)
    score = score_questions({"no-useful-link": result})
    assert score["question_raw_count"] == 1 and score["question_grounding_rate"] == 1
    assert score["question_context_count"] == 0


def test_five_open_fields_require_five_form_slots_without_research(question_input, monkeypatch):
    question_input.research_topic = None
    question_input.gaps = [Gap(field_id=f"subjective.field{i}", reason="missing", current_evidence=[]) for i in range(5)]

    def complete(agent, context, output, **options):
        schema = options["tool_schema"]
        assert options["prompt_name"] == "question_form_round" and options["strict_tool"]
        assert set(schema["properties"]) == set(schema["required"]) == {f"form_{i}" for i in range(1, 6)}
        assert all(slot["$ref"] == "#/$defs/FormQuestionDraft" for slot in schema["properties"].values())
        assert schema["$defs"]["FormTarget"]["properties"]["gap_index"]["enum"] == list(range(5))
        return output.model_validate({f"form_{i+1}": draft_form(i, id=str(i)) for i in range(5)})

    monkeypatch.setattr(llm, "complete", complete)
    result = run_question_generation(question_input)
    assert [q.target_field_ids for q in result.questions] == [[g.field_id] for g in question_input.gaps]
    assert result.raw_count == 5 and score_questions({"form-round": result})["question_acceptance_passed"]


@pytest.mark.parametrize("grounded_research", [True, False])
def test_only_distinct_open_fields_without_supported_research_trigger_five_forms(
    question_input, research_replay, monkeypatch, grounded_research,
):
    question_input.gaps.extend(Gap(field_id=f"field{i}", reason="missing", current_evidence=[]) for i in range(4))
    if not grounded_research:
        question_input.gaps[-1] = question_input.gaps[-2]
        research_replay.pages[URL] = "<nav>No usable passage</nav>"

    def complete(agent, context, output, **options):
        assert options["prompt_name"] == "question_intake"
        assert "context_or_form" in options["tool_schema"]["properties"]
        return slot_response([draft_form()], draft_context() if grounded_research else None)

    monkeypatch.setattr(llm, "complete", complete)
    result = run_question_generation(question_input, research_replay=research_replay)
    expected = ["form_filling", "context_enriching"] if grounded_research else ["form_filling"]
    assert [q.kind for q in result.questions] == expected


@pytest.mark.parametrize("eligible_count", [4, 5])
@pytest.mark.parametrize("terminal_status", ["dont_know", "prefer_not_to_say"])
def test_completed_research_without_usable_passages_offers_only_nonterminal_fields(
    question_input, research_replay, monkeypatch, eligible_count, terminal_status,
):
    eligible = [Gap(field_id=f"field{i}", reason="missing", current_evidence=[]) for i in range(eligible_count)]
    closed = Gap(field_id="declined", reason="missing", current_evidence=[], terminal_answer_status=terminal_status)
    question_input.gaps = [closed, *eligible]
    research_replay.pages[URL] = "<nav>No usable passage</nav>"

    def complete(agent, context, output, **options):
        assert context.patient_excerpts and not context.fetched_pages
        assert context.clinical_terms == ["Contact dermatitis"]  # research ran
        assert context.gaps == eligible
        schema = options["tool_schema"]
        offered = schema["$defs"]["FormTarget"]["properties"]["gap_index"]["enum"]
        assert offered == list(range(eligible_count))
        expected_prompt = "question_form_round" if eligible_count == 5 else "question_intake"
        assert options["prompt_name"] == expected_prompt
        return output.model_validate({f"form_{i+1}": draft_form(i, id=str(i)) for i in offered})

    monkeypatch.setattr(llm, "complete", complete)
    result = run_question_generation(question_input, research_replay=research_replay)
    assert [q.target_field_ids for q in result.questions] == [[g.field_id] for g in eligible]
    assert result.raw_count == eligible_count and result.rejected_count == 0


def test_five_required_form_slots_still_reject_a_repeated_target(question_input, monkeypatch):
    question_input.research_topic = None
    question_input.gaps = [Gap(field_id=f"field{i}", reason="missing", current_evidence=[]) for i in range(5)]

    def complete(agent, context, output, **options):
        assert options["prompt_name"] == "question_form_round"
        return output.model_validate({
            f"form_{slot}": draft_form(index, id=str(slot)) for slot, index in enumerate([0, 1, 2, 3, 0], 1)
        })

    monkeypatch.setattr(llm, "complete", complete)
    result = run_question_generation(question_input)
    assert [q.target_field_ids for q in result.questions] == [[f"field{i}"] for i in range(4)]
    assert result.raw_count == 5 and result.rejected_count == 1


def test_archived_no_research_round_replays_exact_old_slots_and_prefers_current_recording(question_input, tmp_path, monkeypatch):
    question_input.research_topic = None
    question_input.gaps = [Gap(field_id=f"field{i}", reason="missing", current_evidence=[]) for i in range(5)]
    indexed = IndexedQuestionContext(
        gaps=question_input.gaps, facts=question_input.facts, chief_complaint=question_input.chief_complaint,
        clinical_terms=[], patient_excerpts={"p0": {"message_id": "m1", "quote": QUOTE}}, fetched_pages={},
    )
    monkeypatch.setattr(llm, "Anthropic", lambda **kw: pytest.fail("replay contacted the provider"))
    for prompt_name, last_slot in (("question_intake", "context_or_form"), ("question_form_round", "form_5")):
        prompt = (llm.ROOT / "prompts" / f"{prompt_name}.md").read_text()
        key = llm._replay_key("question_generation", llm._hash(prompt), llm._hash(llm._json(indexed.model_dump(mode="json"))),
                              PlannedCandidates.model_json_schema())
        raw = {f"form_{i+1}": draft_form(i, id=str(i)) for i in range(4)}
        raw[last_slot] = draft_form(4, id=last_slot)
        (tmp_path / f"{key}.json").write_text(json.dumps({"model": "synthetic", "output": raw}))
        result = run_question_generation(question_input, replay=tmp_path)
        assert [q.id for q in result.questions] == ["0", "1", "2", "3", last_slot]
        assert result.raw_count == 5 and result.rejected_count == 0
