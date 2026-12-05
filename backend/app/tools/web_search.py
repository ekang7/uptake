"""Allowlisted web search (SPEC §3[E]).

The server search tool returns encrypted page content, so it only supplies URLs. Pages are fetched
here, and the extracted text is both what the model reads and what quotes are verified against.
"""

import hashlib
import json
import re
import unicodedata
from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from html.parser import HTMLParser

import httpx
from pydantic import BaseModel

from app import llm
from app.models import ALLOWLIST, FetchedPage

MAX_PAGES = 4
# shortcut: pages are cut here to bound the model's input tokens; select passages if quotes get lost.
MAX_CHARS = 12_000
MAX_BYTES = 3_000_000
SEARCH_FEE_USD = 0.01  # per server search, on top of tokens
SKIP = {"head", "script", "style", "noscript", "template", "svg", "nav", "header", "footer"}
BLOCK = {"p", "div", "li", "br", "tr", "td", "th", "section", "h1", "h2", "h3", "h4", "h5", "h6"}


class PHIQueryError(ValueError):
    pass


def _words(s: str) -> str:
    s = unicodedata.normalize("NFKC", s).casefold()
    return f" {' '.join(re.findall(r'[^\W_]+', s))} "


def _is_date(value: str) -> bool:
    try:
        date.fromisoformat(value.strip())
    except ValueError:
        return False
    return True


def _variants(value: str) -> set[str]:
    """The value, each word of a name, and the usual spellings of an ISO date."""
    if not _is_date(value):
        return {value, *(w for w in re.findall(r"[^\W\d_]+", value) if len(w) > 2)}
    d = date.fromisoformat(value.strip())
    forms = {value, d.strftime("%Y%m%d"), f"{d:%B} {d.day} {d.year}", f"{d.day} {d:%B} {d.year}"}
    for m, day in ((f"{d.month:02}", f"{d.day:02}"), (str(d.month), str(d.day))):
        forms |= {f"{m}/{day}/{d.year}", f"{day}/{m}/{d.year}"}
    return forms


def allowed(url: str) -> bool:
    try:
        u = httpx.URL(url)  # the parser that makes the request
    except httpx.InvalidURL:
        return False
    return u.scheme == "https" and any(u.host == d or u.host.endswith("." + d) for d in ALLOWLIST)


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts, self.skipping = [], []

    def handle_starttag(self, tag, attrs):
        if tag == "body":
            self.skipping.clear()  # </head> is optional in HTML
        if tag in SKIP:
            self.skipping.append(tag)
        elif tag in BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.skipping:
            del self.skipping[len(self.skipping) - 1 - self.skipping[::-1].index(tag) :]
        elif tag in BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skipping:
            self.parts.append(data)


def extract_text(html: str) -> str:
    parser = _Text()
    parser.feed(html)
    parser.close()
    lines = (" ".join(line.split()) for line in "".join(parser.parts).split("\n"))
    return "\n".join(filter(None, lines))


def fetch(url: str, client: httpx.Client) -> FetchedPage:
    """Raises ValueError off the allowlist (any redirect hop included) or for non-text content."""
    target = url
    for _ in range(5):
        if not allowed(target):
            raise ValueError(f"URL not on the allowlist: {target}")
        with client.stream("GET", target, follow_redirects=False) as response:
            if response.is_redirect:
                target = str(response.url.join(response.headers["location"]))
                continue
            response.raise_for_status()
            kind = response.headers.get("content-type", "").split(";")[0].strip().lower()
            # shortcut: PDFs are skipped; add a PDF extractor if guideline PDFs are needed.
            if kind not in ("text/html", "text/plain"):
                raise ValueError(f"unsupported content type {kind!r}: {target}")
            body = bytearray()
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) > MAX_BYTES:
                    raise ValueError(f"page too large: {target}")
            raw = body.decode(response.encoding or "utf-8", errors="replace")
        text = extract_text(raw) if kind == "text/html" else raw
        # The URL as cited is the one the model was given, which is the final one.
        return FetchedPage(url=target, text=text[:MAX_CHARS], fetched_at=datetime.now(UTC))
    raise ValueError(f"too many redirects: {url}")


def _search_urls(query: str) -> list[str]:
    """One forced server search; the query is the whole message, so there is no prompt."""
    settings = llm._settings()
    # shortcut: borrows the cheapest model field; add Settings.web_search_model to split them.
    model = settings.relevance_classifier_model
    if llm._ledger(settings.spend_ledger_path) >= settings.budget_usd:
        raise llm.BudgetExceeded(f"spend cap of ${settings.budget_usd} reached")
    response = llm._client(settings).messages.create(
        model=model,
        max_tokens=256,  # only the result blocks are read, not the model's answer
        tools=[
            {
                "type": "web_search_20250305",
                "name": "web_search",
                "max_uses": 1,
                "allowed_domains": list(ALLOWLIST),
            }
        ],
        tool_choice={"type": "tool", "name": "web_search"},
        messages=[{"role": "user", "content": query}],
    )
    usage = response.usage
    searches = usage.server_tool_use.web_search_requests if usage.server_tool_use else 0
    cost = llm._cost(model, usage.input_tokens, usage.output_tokens) + searches * SEARCH_FEE_USD
    llm._ledger(settings.spend_ledger_path, cost)
    urls = []
    for block in response.content:
        if block.type == "web_search_tool_result":
            if not isinstance(block.content, list):
                raise llm.LLMError(f"web search failed: {block.content.error_code}")
            urls += [result.url for result in block.content]
    llm.RUNS.mkdir(parents=True, exist_ok=True)
    line = {
        "at": datetime.now(UTC).isoformat(),
        "model": model,
        "input_hash": hashlib.sha256(query.encode()).hexdigest(),  # never the raw query
        "urls": urls,
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "cost_usd": cost,
    }
    with (llm.RUNS / "web_search.jsonl").open("a") as f:
        f.write(json.dumps(line) + "\n")
    return urls


class SearchIn(BaseModel):
    query: str  # clinical terms only


class WebSearch:
    """One per run. `pages` holds every page returned, for the grounding validator."""

    def __init__(
        self,
        patient_details: Mapping[str, object] | Iterable[object],
        client: httpx.Client | None = None,
    ):
        if isinstance(patient_details, Mapping):
            patient_details = patient_details.values()  # iterating a mapping would ban its keys
        self._banned = set()
        for value in (str(v) for v in patient_details if v):
            forms = _variants(value)
            full = forms if _is_date(value) else {value}  # name words match whole words only
            self._banned |= {w for x in forms if (w := _words(x)).strip()}
            # Full values also match inside a longer token ("1990-03-04T00:00"). Very short ones
            # would match almost any query, so they stay whole-word.
            self._banned |= {w for x in full if len(w := _words(x).strip()) >= 4}
        self._client = client or httpx.Client(
            timeout=15, headers={"User-Agent": "Mozilla/5.0 (compatible; research-fetcher/1.0)"}
        )
        self._cache: dict[str, list[FetchedPage]] = {}
        self._snapshots: dict[str, FetchedPage] = {}

    @property
    def pages(self) -> list[FetchedPage]:
        return list(self._snapshots.values())

    def search(self, query: str) -> list[FetchedPage]:
        words = _words(query)
        if any(banned in words for banned in self._banned):
            raise PHIQueryError("query contains patient details; use clinical terms only")
        key = " ".join(query.casefold().split())  # keeps punctuation: "Rh+" is not "Rh-"
        if key not in self._cache:
            found: dict[str, FetchedPage] = {}
            # Fetches are independent, so they run in parallel; pages are still taken in result order.
            pool = ThreadPoolExecutor(max_workers=MAX_PAGES)
            try:
                for page in pool.map(self._fetch, _search_urls(query)):
                    if page and page.text:
                        # One snapshot per URL per run, so every quote checks against the same text.
                        found[page.url] = self._snapshots.setdefault(page.url, page)
                    if len(found) == MAX_PAGES:
                        break
            finally:
                pool.shutdown(wait=False, cancel_futures=True)  # don't wait on fetches no longer needed
            if not found:
                return []  # not cached: a retry may succeed
            self._cache[key] = list(found.values())
        return self._cache[key]

    def _fetch(self, url: str) -> FetchedPage | None:
        try:
            return fetch(url, self._client)
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, LookupError):
            return None  # blocked, off-allowlist or unreadable: try the next result

    @property
    def tool(self) -> llm.Tool:
        return llm.Tool(
            name="web_search",
            description=(
                "Search trusted medical sites. Use clinical terms only, never patient details. "
                "Returns page url and text; quote the text verbatim."
            ),
            input_model=SearchIn,
            run=lambda args: self.search(args.query),
        )
