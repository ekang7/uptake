import json
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from anthropic import APIConnectionError, APITimeoutError, transform_schema
from pydantic import BaseModel

from app import llm
from app.config import Settings


class Request(BaseModel):
    text: str


class Result(BaseModel):
    relevant: bool


@pytest.fixture
def fixture_root(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "ROOT", tmp_path)
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    (prompts / "relevance_classifier.md").write_text("Synthetic prompt")
    return tmp_path


@pytest.fixture
def sdk(monkeypatch):
    constructor = MagicMock()
    monkeypatch.setattr(llm, "Anthropic", constructor)
    client = constructor.return_value.__enter__.return_value.messages
    client.count_tokens.return_value = SimpleNamespace(input_tokens=100)
    client.create.return_value = SimpleNamespace(
        usage=SimpleNamespace(input_tokens=100, output_tokens=5),
        stop_reason="tool_use",
        content=[SimpleNamespace(type="tool_use", name="submit_result", input={"relevant": True})],
    )
    return constructor, client


@pytest.mark.parametrize("strict_tool", [False, True])
def test_record_then_replay_is_offline_and_logs_only_metadata(fixture_root, sdk, strict_tool):
    constructor, client = sdk
    fixtures = fixture_root / "fixtures"
    request = Request(text="private synthetic text UF-0193")
    settings = Settings(_env_file=None, anthropic_api_key="fake-key", classifier_model="test-model")
    tool_options = {"strict_tool": True} if strict_tool else {}
    output = llm.complete(
        "classifier", request, Result, settings=settings, record=fixtures, synthetic=True,
        max_input_tokens=100, **tool_options,
    )

    constructor.assert_called_once()
    assert constructor.call_args.kwargs["max_retries"] == 0
    kwargs = client.create.call_args.kwargs
    assert len(kwargs["tools"]) == 1
    tool = kwargs["tools"][0]
    assert client.count_tokens.call_args.kwargs["tools"] == [tool]
    if strict_tool:
        assert tool["strict"] is True
        assert tool["input_schema"] == transform_schema(Result)
    else:
        assert "strict" not in tool
        assert tool["input_schema"] == Result.model_json_schema()
    key = llm._replay_key(
        "classifier", llm._hash("Synthetic prompt"), llm._hash(llm._json(request.model_dump(mode="json"))),
        Result.model_json_schema(),
    )
    assert (fixtures / f"{key}.json").is_file()
    assert kwargs["tool_choice"]["disable_parallel_tool_use"] is True
    assert llm.complete("classifier", request, Result, replay=fixtures, **tool_options) == output
    with pytest.raises(llm.CompletionError, match="No replay fixture"):
        llm.complete("classifier", Request(text="other"), Result, replay=fixtures)
    constructor.assert_called_once()

    run_data = [path.read_text() for path in (fixture_root / "runs").glob("*.json")]
    assert len(run_data) == 3
    assert all(marker not in run for run in run_data for marker in ("UF-0193", "private synthetic text", "relevant"))
    live = next(record for run in run_data if (record := json.loads(run))["mode"] == "live")
    assert "failure_kind" not in live
    assert live["input_tokens"] == 100
    assert live["output_tokens"] == 5


def test_budget_reserves_then_reconciles_usage(fixture_root, sdk):
    _, client = sdk
    settings = Settings(_env_file=None, anthropic_api_key="fake-key", classifier_model="test-model")
    budget = llm.Budget(Decimal("0.01"), Decimal("10"), Decimal("50"))
    kwargs = dict(settings=settings, budget=budget, max_input_tokens=100, max_output_tokens=100)

    with pytest.raises(llm.CompletionError, match="budget exhausted"):
        llm.complete("classifier", Request(text="synthetic"), Result, **kwargs)
    client.create.assert_not_called()

    with pytest.raises(llm.CompletionError, match="input token cap"):
        llm.complete(
            "classifier", Request(text="synthetic"), Result,
            settings=settings, max_input_tokens=99,
        )
    client.create.assert_not_called()

    budget.limit_usd = Decimal("0.02")
    assert llm.complete("classifier", Request(text="synthetic"), Result, **kwargs).relevant
    assert budget.spent_usd == Decimal("0.00125")
    client.create.assert_called_once()
    records = [json.loads(path.read_text()) for path in (fixture_root / "runs").glob("*.json")]
    assert {row["failure_kind"] for row in records if row["outcome"] == "error"} == {"input_limit", "budget"}


@pytest.mark.parametrize("strict_tool", [False, True])
def test_safe_provider_and_validation_errors(fixture_root, sdk, strict_tool):
    _, client = sdk
    settings = Settings(_env_file=None, anthropic_api_key="fake-key", classifier_model="test-model")
    client.create.return_value.content[0].input = {"relevant": "secret response"}
    with pytest.raises(llm.CompletionError, match="failed validation") as validation:
        llm.complete(
            "classifier", Request(text="Synthetic identifier 0193"), Result, settings=settings, strict_tool=strict_tool,
        )
    assert "secret response" not in str(validation.value)

    client.create.side_effect = APIConnectionError(message="secret provider response", request=None)
    with pytest.raises(llm.CompletionError, match="APIConnectionError") as api:
        llm.complete(
            "classifier", Request(text="Synthetic identifier 0193"), Result, settings=settings, strict_tool=strict_tool,
        )
    assert "secret provider response" not in str(api.value)

    records = [path.read_text() for path in (fixture_root / "runs").glob("*.json")]
    assert len(records) == 2 and all(json.loads(row)["outcome"] == "error" for row in records)
    assert {json.loads(row)["failure_kind"] for row in records} == {"invalid_output", "provider_connection"}
    assert all(marker not in row for row in records for marker in (
        "Synthetic identifier 0193", "secret response", "secret provider response", "fake-key",
    ))


@pytest.mark.parametrize("cap", [4096, 8192])
def test_provider_timeout_keeps_reservation_and_logs_only_kind(fixture_root, sdk, cap):
    constructor, client = sdk
    settings = Settings(_env_file=None, anthropic_api_key="key-0193", classifier_model="test-model")
    budget = llm.Budget(Decimal("1"), Decimal("5"), Decimal("25"))
    client.create.side_effect = APITimeoutError(request=MagicMock())

    with pytest.raises(llm.CompletionError, match="APITimeoutError"):
        llm.complete("classifier", Request(text="private-id-0193"), Result, settings=settings,
                     budget=budget, max_output_tokens=cap)

    client.count_tokens.assert_called_once()
    assert "timeout" not in client.count_tokens.call_args.kwargs
    assert constructor.call_args.kwargs["timeout"] == 60
    assert constructor.call_args.kwargs["max_retries"] == 0
    client.create.assert_called_once()
    args = client.create.call_args.kwargs
    assert args["max_tokens"] == cap
    if cap == 8192:
        assert args["timeout"].as_dict() == {"connect": 60, "read": 120, "write": 60, "pool": 60}
    else:
        assert args["timeout"] == 60
    assert budget.spent_usd == budget.cost(622, cap)
    row, = (fixture_root / "runs").glob("*.json")
    raw = row.read_text()
    assert json.loads(raw)["failure_kind"] == "provider_timeout"
    assert all(marker not in raw for marker in ("private-id-0193", "key-0193", "Request timed out"))


def test_output_token_limit_is_distinct_from_malformed_tool_output(fixture_root, sdk):
    _, client = sdk
    settings = Settings(_env_file=None, anthropic_api_key="fake-key", classifier_model="test-model")
    for stop in ("max_tokens", "end_turn"):
        client.create.return_value.stop_reason = stop
        with pytest.raises(llm.CompletionError, match="complete structured result"):
            llm.complete("classifier", Request(text="synthetic"), Result, settings=settings)
    records = [json.loads(path.read_text()) for path in (fixture_root / "runs").glob("*.json")]
    assert {row["failure_kind"] for row in records} == {"output_limit", "invalid_output"}
