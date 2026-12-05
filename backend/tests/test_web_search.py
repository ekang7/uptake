import json
from decimal import Decimal
from types import SimpleNamespace

import httpx2
import pytest
from anthropic import Anthropic

from app.config import Settings
from app.llm import Budget, CompletionError
from app.tools import web_search as web

QUERY = "patient education eczema"
SOURCE = "https://www.aad.org/guidelines"


@pytest.fixture
def search_provider(monkeypatch):
    def install(*blocks, usage=None, status=200):
        calls = []
        budget = Budget(Decimal(2), Decimal(1), Decimal(2))
        settings = Settings(
            _env_file=None,
            anthropic_api_key="synthetic-offline-key",
            question_generation_model="synthetic-model",
        )

        def respond(request):
            calls.append(request)
            assert budget.spent_usd == Decimal("1.030512")
            payload = json.loads(request.content)
            assert payload["max_tokens"] == 256
            assert payload["tools"][0]["max_uses"] == 3
            if status != 200:
                return httpx2.Response(status, json={"error": {"type": "api_error"}})
            return httpx2.Response(200, json={
                "type": "message", "id": "msg_test", "model": "synthetic-model", "role": "assistant",
                "content": list(blocks), "stop_reason": "end_turn", "stop_sequence": None,
                "usage": usage if usage is not None else {
                    "input_tokens": 100, "output_tokens": 20,
                    "server_tool_use": {"web_search_requests": 2},
                },
            })

        monkeypatch.setattr(web, "Anthropic", lambda **kwargs: Anthropic(
            **kwargs, http_client=httpx2.Client(transport=httpx2.MockTransport(respond)),
        ))
        return SimpleNamespace(settings=settings, budget=budget, cache=web.SearchCache(), calls=calls)

    return install


def result_block(content):
    return {"type": "web_search_tool_result", "tool_use_id": "srvtoolu_test", "content": content}


def search_hit(url, title="Guideline"):
    return {
        "type": "web_search_result", "title": title, "url": url,
        "encrypted_content": "synthetic", "page_age": None,
    }


def run_search(provider):
    return web.search(QUERY, settings=provider.settings, budget=provider.budget, cache=provider.cache)


def test_provider_search_caps_valid_results_and_settles(search_provider):
    provider = search_provider(
        {"type": "text", "text": "Untrusted summary"},
        result_block([search_hit("https://off-list.example"), search_hit(SOURCE, ""), search_hit(SOURCE)]),
        result_block([search_hit(f"{SOURCE}/{i}") for i in range(7)]),
    )
    results = run_search(provider)
    assert [item.url for item in results] == [SOURCE, *(f"{SOURCE}/{i}" for i in range(4))]
    assert run_search(provider) == results
    assert len(provider.calls) == 1
    assert provider.budget.spent_usd == Decimal("0.020140")


@pytest.mark.parametrize("content, error", [
    ([], None),
    ({"type": "web_search_tool_result_error", "error_code": "unavailable"}, "returned an error"),
    ("unexpected", "Malformed"),
])
def test_provider_search_empty_error_and_malformed(search_provider, content, error):
    provider = search_provider(result_block(content))
    if error:
        with pytest.raises(web.ResearchError, match=error):
            run_search(provider)
    else:
        assert run_search(provider) == ()
    assert provider.budget.spent_usd == Decimal("0.020140")


def test_provider_search_retains_reservation_when_usage_is_ambiguous(search_provider):
    provider = search_provider(result_block([]), usage={"input_tokens": 100, "output_tokens": 20})
    assert run_search(provider) == ()
    assert provider.budget.spent_usd == Decimal("1.030512")


def test_provider_search_retains_reservation_after_api_failure(search_provider):
    provider = search_provider(status=500)
    with pytest.raises(web.ResearchError, match="HTTP 500"):
        run_search(provider)
    assert provider.budget.spent_usd == Decimal("1.030512")
    with pytest.raises(CompletionError, match="budget exhausted"):
        run_search(provider)
    assert len(provider.calls) == 1


def test_search_replay_and_cache():
    cache = web.SearchCache(max_entries=1)
    replay = {QUERY: [{"title": "Guideline", "url": SOURCE}]}
    found = web.search(QUERY, replay=replay, cache=cache)
    assert found[0].url == SOURCE
    assert web.search(QUERY, replay={}, cache=cache) == found
    assert web.search("rash clinical guidance", replay={"rash clinical guidance": []}, cache=cache) == ()
    with pytest.raises(web.ResearchError, match="No search replay"):
        web.search(QUERY, replay={}, cache=cache)


@pytest.mark.parametrize(("query", "details"), [
    ("my child has a rash", ()),
    ("Alex   Example eczema", ("alex example",)),
])
def test_search_rejects_patient_details(query, details):
    with pytest.raises(web.ResearchError, match="patient details"):
        web.search(query, patient_details=details, replay={})


def test_fetch_returns_unmodified_text():
    body = "<html><body>Keep <b>these words</b> verbatim.</body></html>"
    transport = httpx2.MockTransport(lambda _: httpx2.Response(
        200, headers={"content-type": "text/html; charset=utf-8"}, content=body.encode(),
    ))
    with httpx2.Client(transport=transport) as client:
        page = web.fetch(SOURCE, client=client)
    assert page.url == SOURCE
    assert page.text == body


@pytest.mark.parametrize("location", ["/other", "https://off-list.example/"])
def test_fetch_rejects_redirects(location):
    def respond(request):
        assert str(request.url) == SOURCE
        return httpx2.Response(302, headers={"location": location})

    with httpx2.Client(transport=httpx2.MockTransport(respond)) as client:
        with pytest.raises(web.ResearchError, match="not followed"):
            web.fetch(SOURCE, client=client)


def test_fetch_rejects_off_list_effective_url():
    def respond(request):
        request.url = httpx2.URL("https://off-list.example/")
        return httpx2.Response(200, headers={"content-type": "text/html"}, content=b"Untrusted")

    with httpx2.Client(transport=httpx2.MockTransport(respond)) as client:
        with pytest.raises(web.ResearchError, match="outside"):
            web.fetch(SOURCE, client=client)


@pytest.mark.parametrize(("body", "error"), [
    (b"\xff", "could not be decoded"),
    (b"x" * (web.MAX_PAGE_BYTES + 1), "too large"),
])
def test_fetch_rejects_invalid_or_oversized_body(body, error):
    transport = httpx2.MockTransport(lambda _: httpx2.Response(
        200, headers={"content-type": "text/html"}, content=body,
    ))
    with httpx2.Client(transport=transport) as client:
        with pytest.raises(web.ResearchError, match=error):
            web.fetch(SOURCE, client=client)


@pytest.mark.parametrize("url", [
    "http://aad.org/x", "https://aad.org.evil.example/x", "https://unlisted.aad.org/x",
    "https://127.0.0.1/x", "https://@aad.org/x", "https://aad.org:444/x", "https://aad.org/\nx",
    "https://aad.org/" + "x" * 2_050,
    "https://aad.org/article?email=synthetic@example.test",
])
def test_url_policy_returns_false_for_invalid_urls(url):
    assert web.is_allowed_url(url) is False
    with pytest.raises(web.ResearchError):
        web.validate_url(url)


def test_url_policy_works_offline(monkeypatch):
    def fail_dns(*args, **kwargs):
        pytest.fail("URL predicate must not resolve DNS")

    monkeypatch.setattr("socket.getaddrinfo", fail_dns)
    assert web.is_allowed_url(SOURCE) is True
    assert web.validate_url("https://WWW.AAD.ORG:443/guidelines") == SOURCE
