import importlib.util
import json

import pytest

from app import llm
from app.agents import safety
from app.models import RedFlagResult, SafetyIn, SourceMessage

CASES = {
    c["id"]: c
    for c in map(json.loads, (llm.ROOT / "evals/red_flags/cases.jsonl").read_text().splitlines())
}
# One case per behaviour; replayed from cassettes.
REPLAY = ["emergency-002", "emergency-015", "emergency-007", "historical-001", "near_miss-001", "near_miss-002"]


def make(text, timestamp="2026-11-18T21:15:00+00:00", role="user", reference="2026-11-18", id="m1"):
    message = SourceMessage(
        id=id, source="portal", chat_id="c", chat_title="t", role=role, timestamp=timestamp, text=text
    )
    return SafetyIn(message=message, reference_time=f"{reference}T23:59:59+00:00")


def fake(monkeypatch, flag_class, rule="made_up"):
    calls = []

    def complete(agent, input, output_type):
        calls.append(input)
        return RedFlagResult(flag_class=flag_class, matched_rule=rule, message_id="wrong")

    monkeypatch.setattr(llm, "complete", complete)
    return calls


def test_peeling_rule():
    assert safety._match("My skin is peeling.") == "sjs_ten"


def test_rules_alone_escalate_only_emergencies():
    hits = [c for c in CASES.values() if safety._clearly_current(c["text"])]
    assert {c["class"] for c in hits} <= {"emergency"}
    for text in (
        "I think my mom has chest pain right now.",
        "I'm reading about anaphylaxis right now.",
        "I have no chest pain right now.",
        "My face isn't drooping right now.",
        "My skin is peeling right now. It's just a sunburn.",
    ):
        assert safety._clearly_current(text) is None


def test_clearly_current_skips_llm(monkeypatch):
    calls = fake(monkeypatch, "none")
    out = safety.run_safety(make("I can’t breathe right now."))
    assert (out.flag_class, out.matched_rule, calls) == ("emergency", "breathing", [])


@pytest.mark.parametrize("timestamp", ["2026-03-01T10:00:00+00:00", None])
def test_old_or_undated_asks_llm(monkeypatch, timestamp):
    calls = fake(monkeypatch, "emergency", "breathing")
    out = safety.run_safety(make("I can't breathe right now.", timestamp))
    assert len(calls) == 1
    assert out.flag_class == ("historical" if timestamp else "emergency")
    assert (out.matched_rule, out.message_id) == ("breathing", "m1")


@pytest.mark.parametrize("timestamp", ["2026-11-19T10:00:00+00:00", "2026-11-18T21:15:00"])
def test_future_or_zoneless_timestamp_asks_llm(monkeypatch, timestamp):
    calls = fake(monkeypatch, "emergency")
    safety.run_safety(make("I can't breathe right now.", timestamp))
    assert len(calls) == 1


def test_offset_does_not_change_verdict(monkeypatch):
    fake(monkeypatch, "emergency")
    # One instant, written in two offsets that fall on different calendar days.
    verdicts = {
        safety.run_safety(make("help", stamp)).flag_class
        for stamp in ("2026-11-11T02:00:00+00:00", "2026-11-10T21:00:00-05:00")
    }
    assert verdicts == {"emergency"}


def test_rule_hit_is_never_silently_none(monkeypatch):
    fake(monkeypatch, "none")
    out = safety.run_safety(make("No chest pain, just itchy."))
    assert (out.flag_class, out.matched_rule) == ("historical", "cardiac")
    assert safety.run_safety(make("Just itchy.")).flag_class == "none"


def test_model_rule_wins_over_unrelated_keyword(monkeypatch):
    fake(monkeypatch, "emergency", "breathing")
    out = safety.run_safety(make("No chest pain today, but I can't breathe."))
    assert out.matched_rule == "breathing"


def test_scorer_fails_on_outage_and_unknown_id(monkeypatch, capsys):
    spec = importlib.util.spec_from_file_location("score", llm.ROOT / "evals/red_flags/score.py")
    score = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(score)

    def boom(*a):
        raise llm.LLMError("down")

    monkeypatch.setattr(llm, "complete", boom)
    assert score.main(["near_miss-001"]) == 1
    printed = capsys.readouterr().out
    assert "false positives: 0/0" in printed and "errors: 1" in printed
    assert score.main(["nope"]) == 2


def test_assistant_not_screened(monkeypatch):
    calls = fake(monkeypatch, "emergency")
    assert safety.run_safety(make("Chest pain can be serious.", role="assistant")).flag_class == "none"
    assert calls == []


def test_llm_failure_is_not_none(monkeypatch):
    def boom(*a):
        raise llm.LLMError("down")

    monkeypatch.setattr(llm, "complete", boom)
    with pytest.raises(llm.LLMError):
        safety.run_safety(make("hello"))


@pytest.mark.parametrize("case_id", REPLAY)
def test_replayed_cases(case_id):
    c = CASES[case_id]
    out = safety.run_safety(
        make(c["text"], c["message_timestamp"], reference=c["reference_date"], id=case_id)
    )
    expected = {"escalate": "emergency", "flag": "historical", "none": "none"}[c["expected"]]
    if expected == "none" and safety._match(c["text"]):
        expected = "historical"
    assert out.flag_class == expected
