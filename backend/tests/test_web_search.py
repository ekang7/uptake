"""Offline: search URLs and a page excerpt recorded from a live run; HTTP is mocked."""

import json
import time
from datetime import date
from pathlib import Path
from types import SimpleNamespace as NS

import httpx
import pytest

from app import llm
from app.models import quote_in
from app.tools import web_search as ws

CASSETTE = json.loads((Path(__file__).parent / "cassettes/web_search/headache.json").read_text())
QUERY, URLS = CASSETTE["query"], [*CASSETTE["urls"], "https://example.com/x"]
PAGE_URL = next(iter(CASSETTE["pages"]))
DETAILS = ["Zed Testperson", "1990-03-04", ""]


@pytest.fixture
def env(tmp_path, monkeypatch):
    settings = NS(
        relevance_classifier_model="claude-haiku-5-5",
        budget_usd=100,
        spend_ledger_path=tmp_path / "spend.json",
    )
    log = NS(searches=[], requests=[], settings=settings)

    def create(**kw):
        log.searches.append(kw)
        block = NS(type="web_search_tool_result", content=[NS(url=u) for u in URLS])
        usage = NS(
            input_tokens=1000,
            output_tokens=100,
            server_tool_use=NS(web_search_requests=1),
        )
        return NS(content=[block], usage=usage)

    def handler(request):
        log.requests.append(str(request.url))
        html = CASSETTE["pages"].get(str(request.url))
        if html is None:
            return httpx.Response(403)
        return httpx.Response(200, html=html)

    monkeypatch.setattr(llm, "_settings", lambda: settings)
    monkeypatch.setattr(llm, "_client", lambda s: NS(messages=NS(create=create)))
    monkeypatch.setattr(llm, "RUNS", tmp_path / "runs")
    log.client = httpx.Client(transport=httpx.MockTransport(handler))
    return log


def test_search_returns_verifiable_cached_recorded_pages(env):
    web = ws.WebSearch(DETAILS, env.client)
    pages = web.search(QUERY)
    assert [p.url for p in pages] == [PAGE_URL]  # blocked results are skipped
    assert quote_in(pages[0].text, "Most headaches aren't a symptom of a life-threatening")
    assert "tracking" not in pages[0].text and "Skip to Content" not in pages[0].text
    fetched = len(env.requests)
    assert "https://example.com/x" not in env.requests
    assert web.search(f"  {QUERY.upper()} ") == pages
    assert (len(env.searches), len(env.requests), web.pages) == (1, fetched, pages)
    assert env.searches[0]["messages"] == [{"role": "user", "content": QUERY}]
    assert json.loads(env.settings.spend_ledger_path.read_text())["total_usd"] > 0.01
    assert web.tool.run(web.tool.input_model(query=QUERY)) == pages


@pytest.mark.parametrize(
    "query",
    [
        "headache zed testperson",
        "TESTPERSON headache",
        "headache born 1990-03-04",
        "headache 3/4/1990",
        "headache March 4, 1990",
        "headache 1990-03-04T00:00:00Z",
        "headache 19900304T0000",
        "headache 3/4/1990x",
    ],
)
def test_phi_query_rejected_before_any_request(env, query):
    web = ws.WebSearch(DETAILS, env.client)
    with pytest.raises(ws.PHIQueryError) as error:
        web.search(query)
    assert "estperson" not in str(error.value)
    assert env.searches == env.requests == web.pages == []


def test_phi_from_a_mapping_with_a_date(env):
    web = ws.WebSearch({"name": "Zed Testperson", "dob": date(1990, 3, 4)}, env.client)
    for query in ("headache testperson", "headache 03/04/1990"):
        with pytest.raises(ws.PHIQueryError):
            web.search(query)
    assert env.searches == []


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/a",
        "https://nih.gov.evil.com/a",
        "https://evilnih.gov/a",
        "https://nih.gov@evil.com/a",
        "http://www.nih.gov/a",
    ],
)
def test_off_allowlist_url_rejected(env, url):
    with pytest.raises(ValueError, match="allowlist"):
        ws.fetch(url, env.client)
    assert env.requests == []


@pytest.mark.parametrize("follow", [False, True])
def test_redirect_off_allowlist_is_not_followed(follow):
    seen = []

    def handler(request):
        seen.append(request.url.host)
        return httpx.Response(302, headers={"location": "https://example.com/"})

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=follow)
    with pytest.raises(ValueError, match="allowlist"):
        ws.fetch("https://www.cdc.gov/x", client)
    assert seen == ["www.cdc.gov"]


def test_one_snapshot_per_url_and_punctuation_kept_in_cache_key(env):
    version = iter(("first", "second"))
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(200, html=f"<p>{next(version)}</p>")
            if str(r.url) == PAGE_URL
            else httpx.Response(403)
        )
    )
    web = ws.WebSearch([], client)
    first, second = web.search("Rh+ pregnancy"), web.search("Rh- pregnancy")
    assert len(env.searches) == 2
    assert first == second == web.pages
    assert second[0].text == "first"


def test_log_has_query_hash_not_query(env):
    ws.WebSearch([], env.client).search("zebra symptom")
    line = (llm.RUNS / "web_search.jsonl").read_text()
    assert "zebra" not in line and len(json.loads(line)["input_hash"]) == 64


def test_spend_cap_blocks_search(env):
    env.settings.budget_usd = 0
    with pytest.raises(llm.BudgetExceeded):
        ws.WebSearch([], env.client).search(QUERY)
    assert env.searches == []


def test_text_survives_unclosed_head_and_inline_tags():
    assert ws.extract_text("<head><meta><body><p>head<b>ache</b> &amp; aura</p>") == "headache & aura"


def test_parallel_fetch_keeps_result_order_skips_failures_and_stops_at_max(env, monkeypatch):
    base = PAGE_URL.split("/", 3)[:3]
    urls = ["/".join([*base, f"p{i}"]) for i in range(8)]
    monkeypatch.setattr(ws, "_search_urls", lambda q: urls)

    def handler(request):
        i = int(str(request.url).rsplit("p", 1)[1])
        if i == 1:
            return httpx.Response(403)
        time.sleep(0.05 * (4 - i) if i < 4 else 0)  # earlier results answer last
        return httpx.Response(200, html=f"<p>page {i}</p>")

    web = ws.WebSearch([], httpx.Client(transport=httpx.MockTransport(handler)))
    pages = web.search("eczema")
    assert [p.text for p in pages] == ["page 0", "page 2", "page 3", "page 4"]
