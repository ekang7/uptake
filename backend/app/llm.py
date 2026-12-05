"""Typed Claude calls and deterministic synthetic replay."""

import json
import logging
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from hashlib import sha256
from pathlib import Path
from threading import Lock
from time import monotonic
from uuid import uuid4

from anthropic import Anthropic, APIConnectionError, APIError, APITimeoutError, Timeout, transform_schema
from pydantic import BaseModel, ValidationError

from .config import Settings

ROOT = Path(__file__).resolve().parents[2]
PROMPTS = {
    "classifier": "relevance_classifier",
    "safety": "safety",
    "extraction": "extractor",
    "reconciliation": "reconciler",
    "completeness": "completeness",
    "question_generation": "question_gen",
    "summarization": "summarizer",
    "simulated_patient": "simulated_patient",
}
# SDK debug traces can include the request body and provider response.
logging.getLogger("anthropic._base_client").disabled = True


class FailureKind(StrEnum):
    LOCAL = "local"
    PROVIDER_TIMEOUT = "provider_timeout"
    PROVIDER_CONNECTION = "provider_connection"
    PROVIDER_ERROR = "provider_error"
    BUDGET = "budget"
    INPUT_LIMIT = "input_limit"
    OUTPUT_LIMIT = "output_limit"
    INVALID_OUTPUT = "invalid_output"


class CompletionError(RuntimeError):
    def __init__(self, message: str, kind: FailureKind = FailureKind.LOCAL):
        super().__init__(message)
        self.kind = kind


@dataclass
class Budget:
    """Share one instance across a live eval and set rates to cover every selected model."""

    limit_usd: Decimal
    input_usd_per_million: Decimal
    output_usd_per_million: Decimal
    spent_usd: Decimal = field(default=Decimal(0), init=False)
    _lock: Lock = field(default_factory=Lock, init=False, repr=False)

    def __post_init__(self):
        if any(
            not value.is_finite() or value <= 0
            for value in (self.limit_usd, self.input_usd_per_million, self.output_usd_per_million)
        ):
            raise ValueError("Budget and token prices must be finite and positive")

    def cost(self, input_tokens: int, output_tokens: int) -> Decimal:
        return (input_tokens * self.input_usd_per_million + output_tokens * self.output_usd_per_million) / 1_000_000

    def reserve(self, input_tokens: int, output_tokens: int) -> Decimal:
        reserved = self.cost(input_tokens, output_tokens)
        with self._lock:
            if self.spent_usd + reserved > self.limit_usd:
                raise CompletionError("Live eval budget exhausted", FailureKind.BUDGET)
            self.spent_usd += reserved
        return reserved

    def settle(self, reserved: Decimal, input_tokens: int, output_tokens: int) -> None:
        with self._lock:
            self.spent_usd += self.cost(input_tokens, output_tokens) - reserved


def _json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _hash(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def _replay_key(agent: str, prompt_hash: str, input_hash: str, schema: dict) -> str:
    return _hash(_json([agent, prompt_hash, input_hash, schema]))


def has_replay_fixture(
    agent: str, input: BaseModel, output_type: type[BaseModel], replay: Path, *, prompt_name: str | None = None,
) -> bool:
    prompt = (ROOT / "prompts" / f"{prompt_name or PROMPTS[agent]}.md").read_text(encoding="utf-8")
    key = _replay_key(agent, _hash(prompt), _hash(_json(input.model_dump(mode="json"))), output_type.model_json_schema())
    return (replay / f"{key}.json").is_file()


def write_run_metadata(metadata: dict[str, object], started: float) -> None:
    """Persist only safe identifiers, usage, and outcome supplied by the caller."""
    record = {**metadata, "duration_ms": round((monotonic() - started) * 1_000)}
    runs = ROOT / "runs"
    try:
        runs.mkdir(parents=True, exist_ok=True)
        (runs / f"{uuid4().hex}.json").write_text(_json(record) + "\n", encoding="utf-8")
    except OSError:
        logging.getLogger(__name__).warning("Unable to save LLM run metadata")


def complete[Output: BaseModel](
    agent: str,
    input: BaseModel,
    output_type: type[Output],
    *,
    settings: Settings | None = None,
    replay: Path | None = None,
    record: Path | None = None,
    synthetic: bool = False,
    budget: Budget | None = None,
    max_input_tokens: int | None = None,
    max_output_tokens: int = 4096,
    prompt_name: str | None = None,
    strict_tool: bool = False,
    tool_schema: dict | None = None,
) -> Output:
    """Return one locally validated tool result. A supplied tool schema constrains provider generation."""
    if agent not in PROMPTS:
        raise CompletionError("Unknown completion agent")
    if record is not None and (replay is not None or not synthetic):
        raise CompletionError("Recording requires an explicit synthetic live call")
    if max_output_tokens <= 0 or (max_input_tokens is not None and max_input_tokens <= 0):
        raise CompletionError("Token caps must be positive")
    if replay is None:
        settings = settings if settings is not None else Settings()
    model = getattr(settings, f"{agent}_model", None)
    prompt_path = ROOT / "prompts" / f"{prompt_name or PROMPTS[agent]}.md"
    started = monotonic()
    metadata = {
        "agent": agent,
        "model": model,
        "mode": "replay" if replay is not None else "live",
        "outcome": "error",
        "input_tokens": None,
        "output_tokens": None,
    }
    try:
        try:
            prompt = prompt_path.read_text(encoding="utf-8")
        except OSError:
            raise CompletionError(f"Missing prompt {prompt_path.name}") from None
        payload = _json(input.model_dump(mode="json"))
        schema = output_type.model_json_schema()
        prompt_hash = _hash(prompt)
        input_hash = _hash(payload)
        metadata.update(prompt_hash=prompt_hash, input_hash=input_hash)
        key = _replay_key(agent, prompt_hash, input_hash, schema)
        if replay is not None:
            try:
                fixture = json.loads((replay / f"{key}.json").read_text(encoding="utf-8"))
                raw = fixture["output"]
                recorded_model = fixture["model"]
                if not isinstance(recorded_model, str):
                    raise TypeError
                metadata["model"] = recorded_model
            except FileNotFoundError:
                raise CompletionError(f"No replay fixture for {agent} ({key})") from None
            except (OSError, ValueError, KeyError, TypeError):
                raise CompletionError(f"Invalid replay fixture for {agent} ({key})") from None
        else:
            if record is not None and (record / f"{key}.json").exists():
                raise CompletionError(f"Replay fixture already exists for {agent} ({key})")
            if settings is None or settings.anthropic_api_key is None or model is None:
                raise CompletionError(f"Configure ANTHROPIC_API_KEY and {agent.upper()}_MODEL")
            tool = {
                "name": "submit_result",
                "description": "Return the structured result.",
                "input_schema": schema if tool_schema is None else tool_schema,
            }
            if strict_tool:
                tool.update(
                    input_schema=transform_schema(output_type if tool_schema is None else tool_schema),
                    strict=True,
                )
            request = {
                "model": model,
                "system": prompt,
                "messages": [{"role": "user", "content": payload}],
                "tools": [tool],
                "tool_choice": {
                    "type": "tool", "name": "submit_result", "disable_parallel_tool_use": True,
                },
            }
            try:
                with Anthropic(
                    api_key=settings.anthropic_api_key.get_secret_value(),
                    base_url="https://api.anthropic.com",
                    max_retries=0,
                    timeout=60,
                ) as client:
                    if budget is not None or max_input_tokens is not None:
                        estimated = client.messages.count_tokens(**request).input_tokens
                        if max_input_tokens is not None and estimated > max_input_tokens:
                            raise CompletionError("Completion exceeds the input token cap", FailureKind.INPUT_LIMIT)
                    if budget is not None:
                        # Count Tokens gives an estimate. Retain the reserve on ambiguous failures.
                        reserved = budget.reserve((estimated * 11 + 9) // 10 + 512, max_output_tokens)
                    # Only generation needs longer reads for larger structured responses.
                    timeout = Timeout(60, read=120) if max_output_tokens >= 8192 else 60
                    message = client.messages.create(**request, max_tokens=max_output_tokens, timeout=timeout)
            except APIError as error:
                status = getattr(error, "status_code", None)
                detail = f" (HTTP {status})" if isinstance(status, int) else ""
                if isinstance(error, APITimeoutError):
                    kind = FailureKind.PROVIDER_TIMEOUT
                elif isinstance(error, APIConnectionError):
                    kind = FailureKind.PROVIDER_CONNECTION
                else:
                    kind = FailureKind.PROVIDER_ERROR
                raise CompletionError(f"Claude {type(error).__name__}{detail}", kind) from None
            usage = message.usage
            input_tokens = usage.input_tokens
            output_tokens = usage.output_tokens
            metadata.update(input_tokens=input_tokens, output_tokens=output_tokens)
            if budget is not None:
                budget.settle(reserved, input_tokens, output_tokens)
            if max_input_tokens is not None and input_tokens > max_input_tokens:
                raise CompletionError("Claude reported usage above the input token cap", FailureKind.INPUT_LIMIT)
            tool_blocks = [block for block in message.content if block.type == "tool_use"]
            if (
                message.stop_reason != "tool_use"
                or len(tool_blocks) != 1
                or tool_blocks[0].name != "submit_result"
            ):
                kind = FailureKind.OUTPUT_LIMIT if message.stop_reason == "max_tokens" else FailureKind.INVALID_OUTPUT
                raise CompletionError("Claude did not return exactly one complete structured result", kind)
            raw = tool_blocks[0].input
        try:
            result = output_type.model_validate(raw)
        except ValidationError as error:
            raise CompletionError(
                f"Structured result failed validation ({error.error_count()} errors)", FailureKind.INVALID_OUTPUT,
            ) from None
        if record is not None:
            record.mkdir(parents=True, exist_ok=True)
            with (record / f"{key}.json").open("x", encoding="utf-8") as fixture_file:
                fixture_file.write(_json({"model": model, "output": result.model_dump(mode="json")}) + "\n")
        metadata["outcome"] = "ok"
        return result
    except CompletionError as error:
        metadata["failure_kind"] = error.kind
        raise
    finally:
        if metadata["outcome"] == "error":
            metadata.setdefault("failure_kind", FailureKind.LOCAL)
        write_run_metadata(metadata, started)
