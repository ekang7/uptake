import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType

import pytest

import app
from app import llm
from app.agents.question_gen import generate, run_question_gen
from app.models import FetchedPage, FollowUpQuestion, Gap, QuestionGenIn, QuestionGenOut, SourceMessage
from evals.metrics_questions import question_input

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("pid", ["p01", "p02"])
def test_recorded_run_passes_the_real_validators(pid):
    """Replays cassette and fetched pages; UPTAKE_LLM_MODE=record re-records them live."""
    out, passed, proposed = generate(question_input(ROOT / "fixtures" / "patients" / pid))
    assert passed / proposed >= 0.9
    assert any(q.kind == "context_enriching" for q in out.questions)


def question(priority, targets=(), text="ok", kind="form_filling"):
    return FollowUpQuestion(id="x", kind=kind, text=text, answer_type="free_text",
                            target_field_ids=list(targets), clinical_rationale="r", priority=priority)


@pytest.fixture
def stubs(monkeypatch, tmp_path):
    """Stands in for B5, B6, B7 and the model."""
    state = {"pages": [FetchedPage(url="https://nih.gov/a", text="t", fetched_at=datetime.now(UTC))]}

    class WebSearch:
        def __init__(self, details):
            state["details"] = details
            self._banned = {" jane "}
            self.pages = state["pages"]
            self.tool = llm.Tool("web_search", "d", Gap, lambda a: [])

    class PHIQueryError(ValueError):
        pass

    def check_question(q, open_gaps, messages, pages):
        state["checked_pages"], state["quotable"] = pages, set(messages)
        return ["bad"] if q.text == "bad" else []

    def complete(agent, input, out, tools):
        state["tools"] = {t.name: t for t in tools}
        state["sent"] = input
        return QuestionGenOut(questions=state["questions"])

    def module(name, parent, **attrs):
        mod = ModuleType(name)
        mod.__dict__.update(attrs)
        monkeypatch.setitem(sys.modules, name, mod)
        monkeypatch.setattr(parent, name.rsplit(".", 1)[1], mod, raising=False)
        return mod

    tools = module("app.tools", app)
    module("app.tools.web_search", tools, WebSearch=WebSearch, PHIQueryError=PHIQueryError,
           _words=lambda s: f" {s.lower()} ")
    module("app.tools.clinical_tables", tools, search=lambda table, term: [(None, term)])
    module("app.validators", app, check_question=check_question,
           order_batch=lambda qs: sorted(qs, key=lambda q: (q.text == "sensitive", q.priority)))
    monkeypatch.setattr(llm, "complete", complete)
    monkeypatch.setattr(llm, "CASSETTES", tmp_path)
    monkeypatch.setenv("UPTAKE_LLM_MODE", "live")
    return state


def message(id, role):
    return SourceMessage(id=id, source="paste", chat_id="c", chat_title="t", role=role,
                         timestamp=None, text="hi")


INPUT = QuestionGenIn(gaps=[], facts=[], chief_complaint="rash",
                      messages=[message("u", "user"), message("a", "assistant")])


def test_filters_then_caps_by_priority_then_orders(stubs):
    stubs["questions"] = [
        question(5, ["f"]), question(1, ["a"], "sensitive"), question(1, ["z"], "bad"),
        question(2, ["b"]), question(3, ["a", "c"]), question(2, ["d"]), question(3, ["e"]),
        question(4, ["g"]),
    ]
    out, passed, proposed = generate(INPUT, ["Jane"])
    # "bad" fails validation, ["a", "c"] repeats a gap, priority 5 misses the cap.
    assert (passed, proposed) == (6, 8)
    assert [q.target_field_ids for q in out.questions] == [["b"], ["d"], ["e"], ["g"], ["a"]]
    assert len({q.id for q in out.questions}) == 5
    assert stubs["details"] == ["Jane"]
    assert stubs["quotable"] == {"u"} and [m.id for m in stubs["sent"].messages] == ["u"]


def test_clinical_tables_rejects_patient_details(stubs):
    stubs["questions"] = []
    run_question_gen(INPUT, patient_details=["Jane"])
    tool = stubs["tools"]["clinical_tables"]
    assert tool.run(tool.input_model(table="rxterms", term="cetirizine"))
    with pytest.raises(ValueError):
        tool.run(tool.input_model(table="conditions", term="jane rash"))


def test_replay_reloads_recorded_pages(stubs, monkeypatch):
    stubs["questions"] = [question(1)]
    recorded = stubs["pages"]
    monkeypatch.setenv("UPTAKE_LLM_MODE", "record")
    run_question_gen(INPUT)
    stubs["pages"] = []  # replay runs no tools
    monkeypatch.setenv("UPTAKE_LLM_MODE", "replay")
    run_question_gen(INPUT)
    assert stubs["checked_pages"] == recorded
