import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app import llm
from app.agents.question_gen import generate, run_question_gen
from app.models import FetchedPage, FollowUpQuestion, Gap, QuestionGenIn, QuestionGenOut, SourceMessage
from app.tools import clinical_tables, web_search

ROOT = Path(__file__).resolve().parents[2]
sys.path.append(str(ROOT))  # for evals/

from evals.metrics_questions import question_input  # noqa: E402


def test_recorded_runs_pass_the_real_validators():
    """Replays cassettes and fetched pages; UPTAKE_LLM_MODE=record re-records them live."""
    kinds = set()
    for pid in ("p01", "p02"):
        # Room for both extra kinds; whether a patient needs a history_update is the model's call.
        qin = question_input(ROOT / "fixtures" / "patients" / pid).model_copy(update={"extra_slots": 3})
        out, passed, proposed = generate(qin)
        assert passed / proposed >= 0.9
        kinds |= {q.kind for q in out.questions}
    assert {"history_update", "context_enriching"} <= kinds


def question(priority, targets=(), text=None):
    text = text or f"About {' '.join(targets)}?"
    return FollowUpQuestion(id="x", kind="form_filling", text=text, answer_type="free_text",
                            target_field_ids=list(targets), clinical_rationale="r", priority=priority)


@pytest.fixture
def fake(monkeypatch, tmp_path):
    """Fakes only the model and the network."""
    state = {"questions": [], "pages": [FetchedPage(url="https://nih.gov/a", text="t", fetched_at=datetime.now(UTC))]}

    def complete(agent, input, out, tools):
        state["tools"] = {t.name: t for t in tools}
        state["sent"] = input
        return QuestionGenOut(questions=state["questions"])

    monkeypatch.setattr(llm, "complete", complete)
    monkeypatch.setattr(llm, "CASSETTES", tmp_path)
    monkeypatch.setattr(web_search.WebSearch, "pages", property(lambda self: state["pages"]))
    monkeypatch.setattr(clinical_tables, "search", lambda table, term: [(None, term)])
    monkeypatch.setenv("UPTAKE_LLM_MODE", "live")
    return state


def message(id, role):
    return SourceMessage(id=id, source="paste", chat_id="c", chat_title="t", role=role,
                         timestamp=None, text="hi")


INPUT = QuestionGenIn(gaps=[Gap(field_id=f, reason="missing") for f in "abcdefg"], facts=[],
                      chief_complaint="rash", messages=[message("u", "user"), message("a", "assistant")])


def test_filters_then_caps_by_priority_then_orders(fake):
    fake["questions"] = [
        question(5, ["f"]), question(1, ["a"], "Do you smoke?"), question(1, ["z"]),
        question(2, ["b"]), question(3, ["a", "c"]), question(2, ["d"]), question(3, ["e"]),
        question(4, ["g"]),
    ]
    out, passed, proposed = generate(INPUT)
    # "z" is not an open gap, ["a", "c"] repeats a gap, priority 5 misses the cap, smoking goes last.
    assert (passed, proposed) == (6, 8)
    assert [q.target_field_ids for q in out.questions] == [["b"], ["d"], ["e"], ["g"], ["a"]]
    assert len({q.id for q in out.questions}) == 5
    assert [m.id for m in fake["sent"].messages] == ["u"]


def test_repeats_are_rejected_before_the_cap(fake):
    asked = [question(1, text=f"Old question {f}?") for f in "abcde"]
    fake["questions"] = [question(1, [f], f"old  QUESTION {f}") for f in "abcde"]
    fake["questions"] += [question(2, ["f"], "Fresh?"), question(3, ["g"], "fresh")]
    out = run_question_gen(INPUT.model_copy(update={"asked": asked}))
    assert [q.target_field_ids for q in out.questions] == [["f"]]


def test_context_question_cannot_target_an_unknown_field(fake):
    evidence = [({"quote": "hi", "message_id": "u"}, {"quote": "t", "source_url": "https://nih.gov/a"})]
    fake["questions"] = [FollowUpQuestion.model_validate(
        question(1, ["z"]).model_dump() | {"kind": "context_enriching", "evidence_snippets": evidence}
    )]
    assert run_question_gen(INPUT).questions == []


def test_drop_log_holds_no_model_text(fake, caplog):
    bad = question(1, ["SECRET-field"], "SECRET text").model_dump()
    bad["evidence_snippets"] = [({"quote": "SECRET", "message_id": "SECRET"},
                                 {"quote": "SECRET", "source_url": "https://SECRET.example"})]
    fake["questions"] = [FollowUpQuestion.model_validate(bad)]
    run_question_gen(INPUT)
    assert "q1" in caplog.text and "SECRET" not in caplog.text


def test_both_tools_reject_patient_details(fake):
    run_question_gen(INPUT, patient_details=["Jane"])
    lookup = fake["tools"]["clinical_tables"]
    assert lookup.run(lookup.input_model(table="rxterms", term="cetirizine"))
    with pytest.raises(web_search.PHIQueryError):
        lookup.run(lookup.input_model(table="conditions", term="jane rash"))
    search = fake["tools"]["web_search"]
    with pytest.raises(web_search.PHIQueryError):
        search.run(search.input_model(query="jane rash"))


def test_replay_reloads_recorded_pages(fake, monkeypatch, tmp_path):
    recorded = fake["pages"]
    monkeypatch.setenv("UPTAKE_LLM_MODE", "record")
    run_question_gen(INPUT)
    (saved,) = (tmp_path / "question_gen").glob("*.pages.json")
    assert json.loads(saved.read_text()) == [p.model_dump(mode="json") for p in recorded]
    fake["pages"] = []  # replay runs no tools
    q = FollowUpQuestion(
        id="x", kind="context_enriching", text="ok", answer_type="free_text", clinical_rationale="r",
        priority=1, evidence_snippets=[({"quote": "hi", "message_id": "u"},
                                        {"quote": "t", "source_url": recorded[0].url})],
    )
    fake["questions"] = [q]
    monkeypatch.setenv("UPTAKE_LLM_MODE", "replay")
    assert run_question_gen(INPUT).questions[0].sources == [recorded[0].url]
