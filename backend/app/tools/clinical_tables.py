"""Small, non-diagnostic lookup wrapper for NLM Clinical Table Search."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Callable
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import urlopen

BASE_URL = "https://clinicaltables.nlm.nih.gov/api"
TIMEOUT_SECONDS = 3.0
CACHE_SECONDS = 300
MAX_CACHE_ENTRIES = 128
MAX_RESULTS = 10


@dataclass(frozen=True)
class ClinicalTableResult:
    # `key` is an NLM lookup key; only `code` is a coding-system identifier.
    key: str
    display: str
    code: str | None = None
    suggested_icd10cm_codes: tuple[tuple[str, str], ...] = ()
    strengths_and_forms: tuple[str, ...] = ()
    rxcuis: tuple[tuple[str, ...], ...] = ()
    rxnorm_id: str | None = None


class ClinicalTableError(Exception):
    """The lookup failed or NLM returned a response we could not interpret."""


Fetch = Callable[[str, float], bytes]
_cache: dict[tuple[str, str, int], tuple[float, tuple[ClinicalTableResult, ...]]] = {}


def _fetch(url: str, timeout: float) -> bytes:
    with urlopen(url, timeout=timeout) as response:
        return response.read()


def _parse_response(payload: object, table: str) -> tuple[ClinicalTableResult, ...]:
    if not isinstance(payload, list) or len(payload) < 4:
        raise ClinicalTableError("Malformed Clinical Tables response")
    total, keys, extras, rows = payload[:4]
    if not isinstance(total, int) or isinstance(total, bool) or total < 0:
        raise ClinicalTableError("Malformed Clinical Tables response")
    if not isinstance(keys, list) or not isinstance(rows, list) or len(keys) != len(rows):
        raise ClinicalTableError("Malformed Clinical Tables response")
    if extras is None:
        extras = {}
    if not isinstance(extras, dict):
        raise ClinicalTableError("Malformed Clinical Tables response")

    def extra(name: str, index: int) -> object:
        values = extras.get(name, [None] * len(keys))
        if not isinstance(values, list) or len(values) != len(keys):
            raise ClinicalTableError("Malformed Clinical Tables response")
        return values[index]

    result: list[ClinicalTableResult] = []
    for index, (key, row) in enumerate(zip(keys, rows, strict=True)):
        if not isinstance(key, str) or not key.strip() or not isinstance(row, list):
            raise ClinicalTableError("Malformed Clinical Tables response")
        if table == "conditions":
            if not row or not isinstance(row[0], str):
                raise ClinicalTableError("Malformed Clinical Tables response")
            codes = extra("icd10cm", index)
            if codes is None:
                codes = []
            if not isinstance(codes, list) or not all(
                isinstance(item, dict) and isinstance(item.get("code"), str) and isinstance(item.get("name"), str)
                for item in codes
            ):
                raise ClinicalTableError("Malformed Clinical Tables response")
            # Conditions' key_id is a MedGen key, not an ICD or SNOMED code.
            result.append(ClinicalTableResult(
                key=key, display=row[0],
                suggested_icd10cm_codes=tuple((item["code"], item["name"]) for item in codes),
            ))
        elif table == "icd10cm":
            if len(row) < 2 or not all(isinstance(value, str) for value in row[:2]):
                raise ClinicalTableError("Malformed Clinical Tables response")
            result.append(ClinicalTableResult(key=key, display=row[1], code=row[0]))
        else:
            if not row or not isinstance(row[0], str):
                raise ClinicalTableError("Malformed Clinical Tables response")
            strengths, rxcuis, rxnorm_id = (
                extra("STRENGTHS_AND_FORMS", index), extra("RXCUIS", index), extra("SXDG_RXCUI", index)
            )
            strengths = [] if strengths is None else strengths
            rxcuis = [] if rxcuis is None else rxcuis
            if not isinstance(strengths, list) or not all(isinstance(item, str) for item in strengths):
                raise ClinicalTableError("Malformed Clinical Tables response")
            if not isinstance(rxcuis, list) or not all(
                isinstance(item, list) and all(isinstance(code, str) for code in item) for item in rxcuis
            ):
                raise ClinicalTableError("Malformed Clinical Tables response")
            if rxnorm_id is not None and not isinstance(rxnorm_id, str):
                raise ClinicalTableError("Malformed Clinical Tables response")
            result.append(ClinicalTableResult(
                key=key, display=row[0], strengths_and_forms=tuple(strengths),
                rxcuis=tuple(tuple(item) for item in rxcuis), rxnorm_id=rxnorm_id,
            ))
    return tuple(result)


def search(table: str, term: str, *, limit: int = 7, fetch: Fetch = _fetch) -> tuple[ClinicalTableResult, ...]:
    """Search using a caller-sanitized clinical lookup term; never pass identifiers or transcript text.

    Returned candidates are not diagnostic conclusions.
    """
    if table not in {"conditions", "icd10cm", "rxterms"}:
        raise ValueError("table must be conditions, icd10cm, or rxterms")
    if not isinstance(term, str) or not term.strip() or len(term) > 120:
        raise ValueError("term must be a non-empty sanitized lookup term of at most 120 characters")
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_RESULTS:
        raise ValueError(f"limit must be between 1 and {MAX_RESULTS}")
    key = (table, term.strip(), limit)
    cached = _cache.get(key)
    now = time.monotonic()
    if cached and cached[0] > now:
        return cached[1]
    result = _lookup(table, term.strip(), limit, fetch)
    if len(_cache) >= MAX_CACHE_ENTRIES:
        _cache.pop(next(iter(_cache)))
    _cache[key] = (now + CACHE_SECONDS, result)
    return result


def _lookup(table: str, term: str, limit: int, fetch: Fetch) -> tuple[ClinicalTableResult, ...]:
    params = {"terms": term, "count": limit}
    if table == "conditions":
        params.update({"df": "consumer_name", "ef": "icd10cm"})
    elif table == "icd10cm":
        params.update({"sf": "code,name", "df": "code,name"})
    else:
        params.update({"ef": "STRENGTHS_AND_FORMS,RXCUIS,SXDG_RXCUI"})
    url = f"{BASE_URL}/{table}/v3/search?{urlencode(params)}"
    try:
        payload = json.loads(fetch(url, TIMEOUT_SECONDS))
        return _parse_response(payload, table)
    except ClinicalTableError:
        raise
    except (URLError, TimeoutError, OSError, ValueError) as exc:
        raise ClinicalTableError("Clinical Tables lookup failed") from exc

def clear_cache() -> None:
    _cache.clear()
