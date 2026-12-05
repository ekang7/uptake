import json

import pytest

from app import llm
from app.agents.question_gen import QuestionCandidates, QuestionInput, ResearchReplay, run_question_generation
from app.eval_questions import score_questions
from app.models import ClinicalFact, Gap, SourceMessage
from app.tools import clinical_tables, web_search

URL = "https://www.nhs.uk/conditions/headaches/"
PAGE = "<p>Some people are sensitive to light.</p>"
QUOTE = "My head hurt after lunch."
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
            id="f1", category="symptom", name="headache", attributes={}, negated=False,
            subject="self", asserted_by="patient", certainty="confirmed", reported_at=None,
            evidence=[{"chat_id": "chat", "message_id": "m1", "quote": QUOTE}],
        )],
        messages=[SourceMessage(
            id="m1", chat_id="chat", chat_title="", source="pasted", role="user",
            timestamp=None, text=f"{QUOTE} {PRIVATE}",
        )],
        chief_complaint=f"Headache. {PRIVATE}",
        research_topic="headache",
    )


@pytest.fixture
def research_replay():
    return ResearchReplay(
        search_results={"headache symptoms history": [{"title": "Headaches", "url": URL}]},
        pages={URL: PAGE},
        clinical_table_response=b'[1, ["C123"], null, [["Recorded headache term"]]]',
    )


def form_question(**changes):
    return {
        "id": "form",
        "kind": "form_filling",
        "text": "When did your headaches first start?",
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
        text="Since the headaches started, has bright light bothered you during one?",
        answer_type="yes_no",
        clinical_rationale="Characterize symptoms that accompany the headache.",
        target_field_ids=[],
        evidence_snippets=[[
            {"message_id": "m1", "quote": QUOTE},
            {"source_url": URL, "quote": "sensitive to light"},
        ]],
        sources=[URL],
        priority=2,
    )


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
    complete = llm.complete
    clinical_search = clinical_tables.search

    def check_clinical_query(table, term, **kwargs):
        assert (table, term) == ("conditions", "headache")
        return clinical_search(table, term, **kwargs)

    def replay_completion(agent, context, output, **options):
        assert [gap.field_id for gap in context.gaps] == [ONSET]
        assert context.patient_excerpts == {"m1": [QUOTE]}
        assert context.fetched_pages == {URL: PAGE}
        assert context.clinical_terms == ["Recorded headache term"]
        prompt = (llm.ROOT / "prompts/question_gen.md").read_text()
        input_hash = llm._hash(llm._json(context.model_dump(mode="json")))
        key = llm._hash(llm._json([agent, llm._hash(prompt), input_hash, QuestionCandidates.model_json_schema()]))
        (tmp_path / f"{key}.json").write_text(json.dumps({
            "model": "synthetic", "output": {"questions": records},
        }))
        return complete(agent, context, output, **options)

    monkeypatch.setattr(clinical_tables, "search", check_clinical_query)
    monkeypatch.setattr(llm, "complete", replay_completion)
    result = run_question_generation(question_input, replay=tmp_path, research_replay=research_replay)

    assert question_input.gaps[1].terminal_answer_status == "dont_know"
    assert [question.id for question in result.questions] == ["form", "context"]
    assert set(result.answer_options.values()) == {"Not sure", "Prefer not to say"}
    assert PRIVATE not in caplog.text
    assert caplog.text.count("Rejected ungrounded question") == len(records) - 2
    assert score_questions({"synthetic": result}) == {
        "question_grounding_rate": 2 / len(records),
        "question_raw_count": len(records),
        "question_fixture_coverage": 1.0,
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
        "question_fixture_coverage": 0.0,
        "question_acceptance_passed": False,
    }


def test_replay_requires_offline_research(question_input, tmp_path):
    with pytest.raises(ValueError, match="requires offline research"):
        run_question_generation(question_input, replay=tmp_path)


def test_open_gap_can_be_answered_without_research(question_input, monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("No lookup should receive an unmapped chief complaint")

    def complete(agent, context, output, **options):
        assert context.fetched_pages == {}
        assert context.clinical_terms == []
        return output(questions=[form_question(
            answer_type="choice", choices=["Within the past week", "More than a week ago"],
        )])

    monkeypatch.setattr(web_search, "search", fail)
    monkeypatch.setattr(clinical_tables, "search", fail)
    monkeypatch.setattr(llm, "complete", complete)
    question_input.research_topic = None
    result = run_question_generation(question_input)
    assert result.questions[0].choices == ["Within the past week", "More than a week ago"]
    assert score_questions({"form-only": result})["question_acceptance_passed"]
