import json
import threading
from types import SimpleNamespace as NS

import pytest
from pydantic import BaseModel

from app import llm


class In(BaseModel):
    text: str


class Out(BaseModel):
    answer: int


def use(name, input, id="t1"):
    return NS(type="tool_use", name=name, input=input, id=id)


class FakeClient:
    def __init__(self, *turns):
        self.turns, self.calls = list(turns), []
        self.messages = self

    def create(self, **kw):
        self.calls.append({**kw, "messages": list(kw["messages"])})
        return NS(
            content=self.turns.pop(0),
            stop_reason="tool_use",
            usage=NS(
                input_tokens=1000, output_tokens=100,
                cache_creation_input_tokens=None, cache_read_input_tokens=0,
            ),
        )


@pytest.fixture
def env(tmp_path, monkeypatch):
    settings = NS(
        demo_model="claude-sonnet-5-5", budget_usd=100, spend_ledger_path=tmp_path / "spend.json"
    )
    (tmp_path / "demo.md").write_text("hello\n")
    monkeypatch.setattr(llm, "PROMPTS", tmp_path)
    monkeypatch.setattr(llm, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(llm, "CASSETTES", tmp_path / "cassettes")
    monkeypatch.setattr(llm, "_settings", lambda: settings)

    def start(mode, *turns):
        client = FakeClient(*turns)
        monkeypatch.setenv("UPTAKE_LLM_MODE", mode)
        monkeypatch.setattr(llm, "_client", lambda s: client)
        env.client = client
        return client

    env = NS(start=start, settings=settings, path=tmp_path)
    return env


def test_record_then_replay(env):
    env.start("record", [use("final_answer", {"answer": 4})])
    assert llm.complete("demo", In(text="x"), Out) == Out(answer=4)
    spent = json.loads(env.settings.spend_ledger_path.read_text())["total_usd"]
    assert spent == pytest.approx(0.003)

    assert "cache_control" not in env.client.calls[0]  # no tools: one turn, nothing to reread
    assert env.client.calls[0]["system"][0]["cache_control"] == {"type": "ephemeral"}

    client = env.start("replay")
    assert llm.complete("demo", In(text="x"), Out) == Out(answer=4)
    assert client.calls == []
    log = [json.loads(l) for l in (env.path / "runs" / "demo.jsonl").read_text().splitlines()]
    assert [l["mode"] for l in log] == ["record", "replay"]
    # git hash-object of "hello\n"
    assert log[0]["prompt_version"] == "ce013625030ba8dba906f756967f9e9ca394464a"
    assert log[0]["input_tokens"] == 1000
    with pytest.raises(llm.LLMError, match="no cassette"):
        llm.complete("demo", In(text="other"), Out)


def test_spend_cap_refuses(env):
    env.settings.spend_ledger_path.write_text('{"total_usd": 100}')
    client = env.start("live")
    with pytest.raises(llm.BudgetExceeded):
        llm.complete("demo", In(text="x"), Out)
    assert client.calls == []


def test_interrupted_ledger_write_keeps_total(env, monkeypatch):
    path = env.settings.spend_ledger_path
    llm._ledger(path, 5)

    def interrupt(*a):
        raise KeyboardInterrupt

    monkeypatch.setattr(llm.os, "replace", interrupt)
    with pytest.raises(KeyboardInterrupt):
        llm._ledger(path, 1)
    assert llm._ledger(path) == 5


def test_tool_loop(env):
    client = env.start(
        "live",
        [use("double", {"text": "ab"}, "a"), use("double", {}, "b")],
        [],
        [use("final_answer", {"answer": "nope"})],
        [use("final_answer", {"answer": 2})],
    )
    tool = llm.Tool("double", "Double the text.", In, lambda i: i.text * 2)
    assert llm.complete("demo", In(text="x"), Out, [tool]) == Out(answer=2)
    good, bad = client.calls[1]["messages"][-1]["content"]
    assert (good["content"], good["is_error"], bad["is_error"]) == ("abab", False, True)
    assert "final_answer" not in client.calls[0].get("tool_choice", {})
    assert client.calls[2]["messages"][-1]["role"] == "user"  # nudge after a text-only turn
    assert client.calls[3]["messages"][-1]["content"][0]["is_error"]
    assert client.calls[0]["cache_control"] == {"type": "ephemeral"}  # tools: the tail is cached


def test_tool_calls_in_one_turn_run_in_parallel(env):
    client = env.start(
        "live",
        [use("wait", {"text": "a"}, "a"), use("wait", {"text": "b"}, "b")],
        [use("final_answer", {"answer": 1})],
    )
    both = threading.Barrier(2, timeout=5)  # sequential calls would time out here
    tool = llm.Tool("wait", "Wait.", In, lambda i: (both.wait(), i.text)[1])
    assert llm.complete("demo", In(text="x"), Out, [tool]) == Out(answer=1)
    results = client.calls[1]["messages"][-1]["content"]
    assert [(r["tool_use_id"], r["content"], r["is_error"]) for r in results] == [
        ("a", "a", False), ("b", "b", False)
    ]


def test_cost_prices_cache_tokens():
    # 1000 uncached + 2000 written at 1.25x input, 10000 read at $0.10/M, 100 out.
    assert llm._cost("claude-sonnet-5-5", 1000, 100, 2000, 10000) == pytest.approx(0.009)


def test_turn_cap(env):
    client = env.start("live", *[[]] * 8)
    with pytest.raises(llm.LLMError, match="8 turns"):
        llm.complete("demo", In(text="x"), Out)
    assert len(client.calls) == 8
