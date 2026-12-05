import json
import re
from pathlib import Path

import httpx
import pytest

from app.tools import clinical_tables as ct

CASSETTES = Path(__file__).parent / "cassettes" / "clinical_tables"


def cassette(table: str, term: str) -> Path:
    return CASSETTES / f"{table}__{re.sub(r'\W+', '_', term)}.json"


@pytest.fixture
def replay(tmp_path, monkeypatch):
    """Serves recorded responses offline; counts requests."""
    monkeypatch.setattr(ct, "_cache_dir", lambda: tmp_path / "cache")
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        table, term = request.url.path.split("/")[2], request.url.params["terms"]
        rec = json.loads(cassette(table, term).read_text())
        return httpx.Response(rec["status"], text=rec["body"])

    return httpx.Client(transport=httpx.MockTransport(handler)), calls


@pytest.mark.parametrize(
    "table, term, first",
    [
        ("icd10cm", "psoriasis", ("L40.0", "Psoriasis vulgaris")),
        ("conditions", "psoriasis", ("2298", "Psoriasis")),
        ("rxterms", "aspirin", ("1294937", "Aspirin (Chewable)")),
    ],
)
def test_search_returns_codes_for_each_table(replay, table, term, first):
    client, _ = replay
    assert ct.search(table, term, client=client)[0] == first


def test_same_term_stays_separate_per_table(replay):
    client, _ = replay
    icd = ct.search("icd10cm", "psoriasis", client=client)
    cond = ct.search("conditions", "psoriasis", client=client)
    assert icd != cond
    assert icd[0][0] == "L40.0" and cond[0][0] == "2298"


def test_no_results_is_empty(replay):
    client, _ = replay
    assert ct.search("icd10cm", "zzqxj", client=client) == []


def test_cache_keys_on_normalized_term(replay):
    client, calls = replay
    ct.search("icd10cm", "Psoriasis", client=client)
    ct.search("icd10cm", "  psoriasis ", client=client)
    assert len(calls) == 1


def test_failed_request_is_not_cached(tmp_path, monkeypatch):
    monkeypatch.setattr(ct, "_cache_dir", lambda: tmp_path / "cache")
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    with pytest.raises(httpx.HTTPStatusError):
        ct.search("rxterms", "aspirin", client=client)
    assert not (tmp_path / "cache").exists()


def test_cache_sits_beside_spend_ledger(tmp_path, monkeypatch):
    monkeypatch.setenv("SPEND_LEDGER_PATH", str(tmp_path / "state" / "spend.json"))
    assert ct._cache_dir() == tmp_path / "state" / "clinical_tables"
