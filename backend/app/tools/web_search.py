"""Allowlisted, bounded web research with same-run source text for quote checks."""

from __future__ import annotations

import hashlib
import json
import re
from collections import OrderedDict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit, urlunsplit

import httpx2 as httpx
from anthropic import APIError, Anthropic
from pydantic import BaseModel, ConfigDict, Field

from ..config import Settings
from .. import llm
from ..llm import Budget

MAX_QUERY_CHARS = 500
MAX_SEARCHES = 3
MAX_RESULTS = 5
MAX_PAGE_BYTES = 64_000
MAX_URL_CHARS = 2_048
# Basic web search has no separate input cap. Reserve the full Claude context window.
MAX_SEARCH_INPUT_TOKENS = 1_000_000
MAX_SEARCH_OUTPUT_TOKENS = 256
# Provider usage includes server-tool accounting beyond generated output tokens.
MAX_SEARCH_BILLED_OUTPUT_TOKENS = 4_096
MAX_CACHE_ENTRIES = 128
REQUEST_TIMEOUT = 8.0
SEARCH_COST_USD = Decimal("0.01")

# Claude can return subdomains of allowed entries. Drop any result without an exact host match before fetch.
_RESEARCH_DOMAINS = {
    "nih.gov", "cdc.gov", "nhs.uk", "mayoclinic.org", "clevelandclinic.org",
    "jamanetwork.com", "aad.org", "acog.org", "aafp.org", "acaai.org",
    "aaaai.org", "asds.net", "bad.org.uk", "dermnetnz.org", "idsociety.org",
    "heart.org", "aap.org", "aans.org", "aan.com", "gi.org", "rheumatology.org",
}
ALLOWED_DOMAINS = frozenset(_RESEARCH_DOMAINS | {f"www.{host}" for host in _RESEARCH_DOMAINS} | {
    "medlineplus.gov", "pubmed.ncbi.nlm.nih.gov", "pmc.ncbi.nlm.nih.gov",
    "www.nhlbi.nih.gov", "www.niaid.nih.gov", "my.clevelandclinic.org",
})


class ResearchError(ValueError):
    """Invalid research input, response, or source URL."""


class SearchResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    title: str = Field(min_length=1, max_length=500)
    url: str = Field(min_length=1, max_length=2048)


class Page(BaseModel):
    """Text is the unmodified decoded response body from this run."""

    model_config = ConfigDict(frozen=True)

    url: str
    text: str


@dataclass
class _CacheEntry:
    expires_at: float
    value: tuple[SearchResult, ...]


class SearchCache:
    """Small in-memory TTL/LRU cache; synthetic inputs only in tests."""

    def __init__(self, max_entries: int = MAX_CACHE_ENTRIES, ttl_seconds: int = 300):
        if max_entries < 1 or ttl_seconds < 1:
            raise ValueError("Cache bounds must be positive")
        self.max_entries = max_entries
        self.ttl_seconds = ttl_seconds
        self._items: OrderedDict[str, _CacheEntry] = OrderedDict()
        self._lock = Lock()

    def get(self, key: str, now: float) -> tuple[SearchResult, ...] | None:
        with self._lock:
            entry = self._items.get(key)
            if entry is None:
                return None
            if entry.expires_at <= now:
                del self._items[key]
                return None
            self._items.move_to_end(key)
            return entry.value

    def put(self, key: str, value: tuple[SearchResult, ...], now: float) -> None:
        with self._lock:
            self._items[key] = _CacheEntry(now + self.ttl_seconds, value)
            self._items.move_to_end(key)
            while len(self._items) > self.max_entries:
                self._items.popitem(last=False)


_CACHE = SearchCache()


def validate_url(url: str, *, allowed_domains: frozenset[str] = ALLOWED_DOMAINS) -> str:
    """Return canonical URL only when HTTPS host is allowlisted."""
    if not allowed_domains or not allowed_domains <= ALLOWED_DOMAINS:
        raise ResearchError("Research domains must be explicitly allowlisted")
    if not isinstance(url, str) or len(url) > MAX_URL_CHARS or re.search(r"[\s\x00-\x1f\x7f\\]", url):
        raise ResearchError("Invalid source URL")
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        port = parts.port
    except (ValueError, UnicodeError):
        raise ResearchError("Invalid source URL") from None
    if (parts.scheme != "https" or parts.username is not None or parts.password is not None
            or port not in (None, 443) or parts.netloc.endswith(":") or "#" in url):
        raise ResearchError("Source URL must be a plain HTTPS allowlisted URL")
    if re.search(r"(?:^|&)(?:api[_-]?key|access[_-]?token|auth|dob|email|mrn|password|patient|secret|ssn|token)=[^&]+", parts.query, re.I):
        raise ResearchError("Source URL must not contain sensitive query values")
    if host not in allowed_domains:
        raise ResearchError("Source URL is outside the research allowlist")
    return urlunsplit(("https", host, parts.path or "/", parts.query, ""))


def is_allowed_url(url: str) -> bool:
    """Pure production URL predicate for the grounding validator."""
    try:
        validate_url(url)
    except ResearchError:
        return False
    return True


def _contains_sensitive_text(query: str) -> bool:
    # Search is for general research queries only; reject likely identifiers and free-form clinical text.
    return bool(
        re.search(r"\b\d{3}-\d{2}-\d{4}\b|\b\d{10,}\b|\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", query, re.I)
        or re.search(r"\b(i am|i have|my child|my mother|my father|name is|dob|date of birth|mrn)\b", query, re.I)
        or len(query.split()) > 24
    )


def _validate_query(query: str, patient_details: Iterable[str]) -> str:
    if not isinstance(query, str) or not query.strip() or len(query) > MAX_QUERY_CHARS:
        raise ResearchError("Query must be non-empty and within the length limit")
    query = query.strip()
    normalized = " ".join(query.casefold().split())
    if _contains_sensitive_text(query) or any(
        detail.strip() and " ".join(detail.casefold().split()) in normalized
        for detail in patient_details
    ):
        raise ResearchError("Search only general medical research; patient details are not allowed")
    return query


def _search_blocks(blocks: object) -> Iterator[dict[str, object]]:
    if not isinstance(blocks, list):
        raise ResearchError("Malformed Claude search response")
    for block in blocks:
        if getattr(block, "type", None) != "web_search_tool_result":
            continue
        content = getattr(block, "content", None)
        if getattr(content, "type", None) == "web_search_tool_result_error":
            raise ResearchError("Claude web search returned an error")
        if not isinstance(content, list):
            raise ResearchError("Malformed Claude search results block")
        for item in content:
            if getattr(item, "type", None) == "web_search_result":
                yield {"url": getattr(item, "url", None), "title": getattr(item, "title", None)}


def _search_fee_tokens(budget: Budget, count: int) -> int:
    tokens = SEARCH_COST_USD * count * 1_000_000 / budget.input_usd_per_million
    return int(tokens.to_integral_value(rounding=ROUND_CEILING))


def _search_usage(response: object) -> dict[str, int] | None:
    usage = getattr(response, "usage", None)
    server_usage = getattr(usage, "server_tool_use", None)
    blocks = getattr(response, "content", None)
    count = getattr(server_usage, "web_search_requests", None)
    if count is None and isinstance(blocks, list) and not any(
        getattr(block, "type", None) in {"server_tool_use", "web_search_tool_result"}
        for block in blocks
    ):
        count = 0
    counts = {
        "input_tokens": getattr(usage, "input_tokens", None),
        "output_tokens": getattr(usage, "output_tokens", None),
        "cache_read_input_tokens": getattr(usage, "cache_read_input_tokens", None),
        "cache_creation_input_tokens": getattr(usage, "cache_creation_input_tokens", None),
        "web_search_requests": count,
    }
    for field in ("cache_read_input_tokens", "cache_creation_input_tokens"):
        if counts[field] is None:
            counts[field] = 0
    if any(type(value) is not int or value < 0 for value in counts.values()):
        return None
    return counts


def _settle_search(budget: Budget, reserved: Decimal, usage: dict[str, int]) -> None:
    count = usage["web_search_requests"]
    read = usage["cache_read_input_tokens"]
    written = usage["cache_creation_input_tokens"]
    input_tokens = usage["input_tokens"] + read + written
    output_tokens = usage["output_tokens"]
    # Charge cache reads at the undiscounted rate and writes at the maximum 1-hour rate.
    budget.settle(reserved, input_tokens + written + _search_fee_tokens(budget, count), output_tokens)
    if count > MAX_SEARCHES or input_tokens > MAX_SEARCH_INPUT_TOKENS or output_tokens > MAX_SEARCH_BILLED_OUTPUT_TOKENS:
        raise ResearchError("Claude reported usage above the search caps")


def search(
    query: str,
    *,
    settings: Settings | None = None,
    budget: Budget | None = None,
    patient_details: Iterable[str] = (),
    replay: dict[str, object] | None = None,
    cache: SearchCache = _CACHE,
    allowed_domains: frozenset[str] = ALLOWED_DOMAINS,
) -> tuple[SearchResult, ...]:
    """Search with clinical terms only. Pass known patient details for exclusion."""
    query = _validate_query(query, patient_details)
    if not allowed_domains or not allowed_domains <= ALLOWED_DOMAINS:
        raise ResearchError("Research domains must be explicitly allowlisted")
    cache_key = hashlib.sha256(json.dumps([query, sorted(allowed_domains), replay is not None]).encode()).hexdigest()
    cached = cache.get(cache_key, monotonic())
    if cached is not None:
        return cached
    if replay is not None:
        if query not in replay:
            raise ResearchError("No search replay fixture for query")
        raw = replay[query]
        if not isinstance(raw, list):
            raise ResearchError("Malformed search response")
    else:
        if budget is None:
            raise ResearchError("Live search requires a shared budget")
        settings = settings if settings is not None else Settings(_env_file=None)
        if settings.anthropic_api_key is None or settings.question_generation_model is None:
            raise ResearchError("Configure Claude credentials and question generation model")
        try:
            prompt = (llm.ROOT / "prompts" / "web_search.md").read_text(encoding="utf-8")
        except OSError:
            raise ResearchError("Missing prompt web_search.md") from None
        reserved = budget.reserve(
            MAX_SEARCH_INPUT_TOKENS + _search_fee_tokens(budget, MAX_SEARCHES),
            MAX_SEARCH_BILLED_OUTPUT_TOKENS,
        )
        started = monotonic()
        metadata = {
            "agent": "web_search",
            "mode": "live",
            "model": settings.question_generation_model,
            "prompt_hash": hashlib.sha256(prompt.encode()).hexdigest(),
            "input_hash": cache_key,
            "outcome": "error",
            "input_tokens": None,
            "output_tokens": None,
        }
        try:
            with Anthropic(
                api_key=settings.anthropic_api_key.get_secret_value(),
                base_url="https://api.anthropic.com", max_retries=0, timeout=REQUEST_TIMEOUT,
            ) as client:
                response = client.messages.create(
                    model=settings.question_generation_model,
                    max_tokens=MAX_SEARCH_OUTPUT_TOKENS,
                    system=prompt.replace("{max_results}", str(MAX_RESULTS)),
                    messages=[{"role": "user", "content": query}],
                    tools=[{
                        "type": "web_search_20250305", "name": "web_search",
                        "max_uses": MAX_SEARCHES, "allowed_domains": sorted(allowed_domains),
                    }],
                )
            usage = _search_usage(response)
            if usage is not None:
                metadata.update(usage)
                _settle_search(budget, reserved, usage)
            raw = list(_search_blocks(getattr(response, "content", None)))
            metadata["outcome"] = "ok"
        except APIError as error:
            status = getattr(error, "status_code", None)
            detail = f" (HTTP {status})" if isinstance(status, int) else ""
            raise ResearchError(f"Claude search {type(error).__name__}{detail}") from None
        finally:
            llm.write_run_metadata(metadata, started)
    results: list[SearchResult] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            url = validate_url(item.get("url"), allowed_domains=allowed_domains)
            result = SearchResult(title=item.get("title"), url=url)
        except ValueError:
            continue
        results.append(result)
        if len(results) == MAX_RESULTS:
            break
    value = tuple(results)
    cache.put(cache_key, value, monotonic())
    return value


def fetch(
    url: str,
    *,
    client: httpx.Client | None = None,
    allowed_domains: frozenset[str] = ALLOWED_DOMAINS,
) -> Page:
    """Return untrusted HTML verbatim for same-run quote verification."""
    canonical = validate_url(url, allowed_domains=allowed_domains)
    owns_client = client is None
    client = client or httpx.Client(timeout=REQUEST_TIMEOUT, follow_redirects=False, trust_env=False)
    try:
        if client.follow_redirects:
            raise ResearchError("Source clients must disable redirects")
        with client.stream("GET", canonical, headers={"Accept": "text/html,application/xhtml+xml"}) as response:
            if 300 <= response.status_code < 400:
                raise ResearchError("Source redirects are not followed")
            if response.status_code != 200:
                raise ResearchError("Source response was unsuccessful")
            if response.headers.get("content-type", "").partition(";")[0].strip().lower() not in (
                "text/html", "application/xhtml+xml",
            ):
                raise ResearchError("Source response is not HTML")
            body = bytearray()
            for chunk in response.iter_bytes(chunk_size=8192):
                body.extend(chunk)
                if len(body) > MAX_PAGE_BYTES:
                    raise ResearchError("Source response is too large")
            effective = validate_url(str(response.url), allowed_domains=allowed_domains)
            return Page(url=effective, text=body.decode(response.encoding or "utf-8"))
    except (LookupError, UnicodeError):
        raise ResearchError("Source response could not be decoded") from None
    except httpx.TimeoutException:
        raise ResearchError("Source fetch timed out") from None
    except httpx.HTTPError:
        raise ResearchError("Source fetch failed") from None
    finally:
        if owns_client:
            client.close()
