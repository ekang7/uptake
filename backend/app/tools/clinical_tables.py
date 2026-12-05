"""NLM Clinical Table Search client (SPEC §3[C], §3[E]). Queries carry clinical terms only."""
import hashlib
import json
from pathlib import Path
from typing import Literal

import httpx

Table = Literal["conditions", "icd10cm", "rxterms"]
API = "https://clinicaltables.nlm.nih.gov/api/{table}/v3/search"
CACHE_DIR = Path.home() / ".local/state/uptake-claude/clinical_tables"  # outside the repo, shared by worktrees
# Only icd10cm returns codes: rxterms RXCUI is null, and conditions ids are not SNOMED.
PARAMS: dict[str, dict[str, str]] = {
    "conditions": {"df": "primary_name"},
    "icd10cm": {"sf": "code,name", "df": "code,name"},
    "rxterms": {"df": "DISPLAY_NAME"},
}
_HTTP = httpx.Client(timeout=10)


def _parse(table: Table, data: list) -> list[tuple[str | None, str]]:
    _, _, _, rows = data  # [total, codes, extra, rows]
    if table == "icd10cm":
        return [(code, name) for code, name in rows]
    return [(None, row[0]) for row in rows]


def search(table: Table, term: str, client: httpx.Client = _HTTP) -> list[tuple[str | None, str]]:
    """(code, display) pairs; code is None when the table has none. Cached on disk by (table, term)."""
    key = " ".join(term.lower().split())
    cache = CACHE_DIR / table / f"{hashlib.sha256(key.encode()).hexdigest()}.json"
    if cache.exists():
        return [tuple(pair) for pair in json.loads(cache.read_text())]
    resp = client.get(API.format(table=table), params={"terms": key, **PARAMS[table]})
    resp.raise_for_status()  # failures are not cached
    result = _parse(table, resp.json())
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(result))
    return result
