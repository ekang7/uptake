"""The only path to the model: complete() runs one agent call (SPEC §4, CLAUDE.md conventions)."""

import fcntl
import hashlib
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError
from pydantic_core import to_json

from app.redact import redact

ROOT = Path(__file__).resolve().parents[2]
PROMPTS = ROOT / "prompts"
RUNS = ROOT / "runs"
CASSETTES = ROOT / "backend" / "tests" / "cassettes"

MAX_TURNS = 8
MAX_TOKENS = 16000
FINAL_TOOL = "final_answer"
# $ per million tokens (input, output, cache read). A model missing here is refused, never costed at zero.
PRICES = {
    "claude-fable-5-2": (8.0, 40.0, 0.20),
    "claude-opus-5-5": (4.0, 20.0, 0.20),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10),
    "claude-haiku-5-5": (0.1, 0.5, 0.01),
    "claude-haiku-4-5": (1.0, 5.0, 0.10),
}
CACHE_WRITE = 1.25  # x input price, 5-minute TTL
# Prompts over this many input tokens are billed at the second price.
LONG_PRICES = {"claude-haiku-5-5": (100_000, (0.5, 2.5, 0.05))}

T = TypeVar("T", bound=BaseModel)


@dataclass
class Tool:
    name: str
    description: str
    input_model: type[BaseModel]
    run: Callable[[Any], Any]  # receives a validated input_model instance


class LLMError(RuntimeError):
    pass


class BudgetExceeded(LLMError):
    pass


def _settings():
    from app.config import Settings

    return Settings()


def _client(settings):
    import anthropic

    return anthropic.Anthropic(api_key=settings.anthropic_api_key or None)


def _ledger(path: Path, add: float = 0.0) -> float:
    """Add to the spend total under an exclusive lock and return the new total."""
    path = Path(path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    # The lock file is never replaced; the ledger is, atomically, so a killed write keeps the total.
    with open(f"{path}.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        total = (json.loads(path.read_text())["total_usd"] if path.exists() else 0.0) + add
        if add:
            tmp = Path(f"{path}.tmp")
            tmp.write_text(json.dumps({"total_usd": total}))
            os.replace(tmp, path)
    return total


def _cost(
    model: str, input_tokens: int, output_tokens: int, cache_write: int = 0, cache_read: int = 0
) -> float:
    """`input_tokens` is the uncached part, as the API reports it."""
    price = PRICES[model]
    if model in LONG_PRICES and input_tokens + cache_write + cache_read > LONG_PRICES[model][0]:
        price = LONG_PRICES[model][1]
    dollars = (input_tokens + cache_write * CACHE_WRITE) * price[0] + output_tokens * price[1]
    return (dollars + cache_read * price[2]) / 1_000_000


def _tool_def(name: str, description: str, model: type[BaseModel]) -> dict:
    return {"name": name, "description": description, "input_schema": model.model_json_schema()}


def _call(settings, model, system, user, output_type, tools, usage):
    if model not in PRICES:
        raise LLMError(f"no price for model {model!r}")
    client = _client(settings)
    by_name = {t.name: t for t in tools}
    # tool_choice stays "auto": forcing a tool is a 400 on current Sonnet and Opus models.
    defs = [_tool_def(t.name, t.description, t.input_model) for t in tools]
    defs.append(
        _tool_def(
            FINAL_TOOL,
            "Submit the final answer. Always finish by calling this tool; plain text is discarded.",
            output_type,
        )
    )
    # The system breakpoint is shared by every call of this agent; with tools, the automatic one
    # also caches the growing conversation between turns. Single-turn calls skip it: a write never read.
    cached_system = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
    tail = {"cache_control": {"type": "ephemeral"}} if tools else {}
    messages = [{"role": "user", "content": user}]

    def run(block):
        try:
            if block.name == FINAL_TOOL:
                return output_type.model_validate(block.input)
            tool = by_name[block.name]
            out = tool.run(tool.input_model.model_validate(block.input))
            return (out if isinstance(out, str) else to_json(out).decode()), False
        except Exception as e:  # reported to the model so it can correct itself
            return f"{type(e).__name__}: {e}", True

    for _ in range(MAX_TURNS):
        # shortcut: concurrent callers can overshoot the cap by their in-flight requests;
        # reserve an estimate up front if that ever matters.
        if _ledger(settings.spend_ledger_path) >= settings.budget_usd:
            raise BudgetExceeded(f"spend cap of ${settings.budget_usd} reached")
        response = client.messages.create(
            model=model, max_tokens=MAX_TOKENS, system=cached_system, tools=defs, messages=messages,
            **tail,
        )
        u = response.usage
        counts = {
            "input_tokens": u.input_tokens,
            "output_tokens": u.output_tokens,
            "cache_creation_input_tokens": u.cache_creation_input_tokens or 0,
            "cache_read_input_tokens": u.cache_read_input_tokens or 0,
        }
        _ledger(settings.spend_ledger_path, _cost(model, *counts.values()))
        for k, v in counts.items():
            usage[k] += v
        if response.stop_reason in ("refusal", "max_tokens"):
            raise LLMError(f"model stopped: {response.stop_reason}")

        messages.append({"role": "assistant", "content": response.content})
        calls = [b for b in response.content if b.type == "tool_use"]
        # Calls in one turn are independent, so they run in parallel; results keep call order.
        with ThreadPoolExecutor(max_workers=max(1, len(calls))) as pool:
            outs = list(pool.map(run, calls))
        for out in outs:
            if isinstance(out, output_type):
                return out
        results = [
            {"type": "tool_result", "tool_use_id": b.id, "content": content, "is_error": error}
            for b, (content, error) in zip(calls, outs)
        ]
        # A turn with no tool call: resend the final tool's instruction as the nudge.
        messages.append({"role": "user", "content": results or defs[-1]["description"]})
    raise LLMError(f"no valid {FINAL_TOOL} within {MAX_TURNS} turns")


def complete(
    agent: str, input: BaseModel, output_type: type[T], tools: list[Tool] | None = None
) -> T:
    """Run one agent. UPTAKE_LLM_MODE: live (default), record, or replay (offline)."""
    mode = os.environ.get("UPTAKE_LLM_MODE", "live")
    if mode not in ("live", "record", "replay"):
        raise LLMError(f"unknown UPTAKE_LLM_MODE {mode!r}")
    settings = _settings()
    model = getattr(settings, f"{agent}_model")
    prompt = (PROMPTS / f"{agent}.md").read_bytes()
    version = hashlib.sha1(b"blob %d\0" % len(prompt) + prompt).hexdigest()  # git blob hash
    user = input.model_dump_json()
    key = hashlib.sha256((model + version + user).encode()).hexdigest()
    cassette = CASSETTES / agent / f"{key}.json"

    usage = dict.fromkeys(
        ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"), 0
    )
    output = error = None
    start = time.monotonic()
    try:
        if mode == "replay":
            # Tools do not run on replay: only the final output is recorded.
            if not cassette.exists():
                raise LLMError(f"no cassette for {agent}: {cassette}")
            output = output_type.model_validate_json(cassette.read_text())
        else:
            output = _call(settings, model, prompt.decode(), user, output_type, tools or [], usage)
            if mode == "record":
                cassette.parent.mkdir(parents=True, exist_ok=True)
                cassette.write_text(output.model_dump_json(indent=2))
        return output
    except (LLMError, ValidationError, OSError) as e:
        error = str(e)
        raise
    except Exception as e:
        error = type(e).__name__
        raise
    finally:
        RUNS.mkdir(parents=True, exist_ok=True)
        line = {
            "at": datetime.now(UTC).isoformat(),
            "agent": agent,
            "mode": mode,
            "prompt_version": version,
            "model": model,
            "input_hash": hashlib.sha256(user.encode()).hexdigest(),
            **redact({"output": output.model_dump(mode="json") if output else None, "error": error}, user),
            "latency_s": round(time.monotonic() - start, 3),
            **usage,
        }
        with (RUNS / f"{agent}.jsonl").open("a") as f:
            f.write(json.dumps(line) + "\n")
