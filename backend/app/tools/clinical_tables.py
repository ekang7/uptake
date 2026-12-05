"""NLM Clinical Table Search client (SPEC §3[C], §3[E]). Queries carry clinical terms only."""
import hashlib
import json
import os
import uuid
from pathlib import Path
from typing import Literal

import httpx

from app.config import Settings

Table = Literal["conditions", "icd10cm", "rxterms"]
API = "https://clinicaltables.nlm.nih.gov/api/{table}/v3/search"
# Per-table display fields. Codes are NLM identifiers, not SNOMED or RxNorm systems: icd10cm codes, conditions key_ids, rxterms RXCUIs.
PARAMS: dict[str, dict[str, str]] = {
    "conditions": {"df": "primary_name"},
    "icd10cm": {"sf": "code,name", "df": "code,name"},
    "rxterms": {"sf": "DISPLAY_NAME,SXDG_RXCUI", "df": "DISPLAY_NAME,SXDG_RXCUI"},
}
_HTTP = httpx.Client(timeout=10)


def _cache_dir() -> Path:
    """Beside the spend ledger, so it sits on the same writable state volume."""
    return Settings().spend_ledger_path.parent / "clinical_tables"


def _parse(table: Table, data: list) -> list[tuple[str | None, str]]:
    _, codes, _, rows = data  # [total, codes, extra, rows]
    if table == "icd10cm":
        return [(code, name) for code, name in rows]
    if table == "rxterms":
        return [(rxcui or None, name) for name, rxcui in rows]
    return [(key_id, row[0]) for key_id, row in zip(codes, rows)]


def search(table: Table, term: str, client: httpx.Client = _HTTP) -> list[tuple[str | None, str]]:
    """(code, display) pairs. Cached on disk by (table, term)."""
    key = " ".join(term.lower().split())
    cache = _cache_dir() / table / f"{hashlib.sha256(key.encode()).hexdigest()}.json"
    if cache.exists():
        return [tuple(pair) for pair in json.loads(cache.read_text())]
    resp = client.get(API.format(table=table), params={"terms": key, **PARAMS[table]})
    resp.raise_for_status()  # failures are not cached
    result = _parse(table, resp.json())
    cache.parent.mkdir(parents=True, exist_ok=True)
    # Atomic, so a parallel lookup of the same term never reads a half-written file.
    tmp = cache.with_name(f"{cache.name}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(result))
    os.replace(tmp, cache)
    return result
