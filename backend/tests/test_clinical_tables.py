import json

import pytest

from app.tools.clinical_tables import ClinicalTableError, clear_cache, search


@pytest.fixture(autouse=True)
def empty_cache():
    clear_cache()
    yield
    clear_cache()


def recorded(payload):
    calls = []

    def fetch(url, timeout):
        calls.append((url, timeout))
        return json.dumps(payload).encode()

    return fetch, calls


def test_conditions_keep_nlm_key_separate_from_suggested_code():
    fetch, calls = recorded([1, ["C123"], {"icd10cm": [[{"code": "L20.9", "name": "Atopic dermatitis"}]]}, [["Eczema"]]])

    result = search("conditions", "eczema", fetch=fetch)

    assert result[0].key == "C123"
    assert result[0].display == "Eczema"
    assert result[0].code is None
    assert result[0].suggested_icd10cm_codes == (("L20.9", "Atopic dermatitis"),)
    assert calls[0][1] == 3.0
    assert "terms=eczema" in calls[0][0]


def test_optional_condition_codes_may_be_missing_or_null():
    missing, _ = recorded([1, ["C123"], None, [["Eczema"]]])
    null, _ = recorded([1, ["C123"], {"icd10cm": [None]}, [["Eczema"]]])

    assert search("conditions", "eczema", fetch=missing)[0].suggested_icd10cm_codes == ()
    assert search("conditions", "eczema", fetch=null)[0].suggested_icd10cm_codes == ()


def test_icd10_returns_code_and_display_separately():
    fetch, _ = recorded([1, ["A15.0"], None, [["A15.0", "Tuberculosis of lung"]]])

    result = search("icd10cm", "tuberculosis", fetch=fetch)

    assert (result[0].key, result[0].code, result[0].display) == (
        "A15.0", "A15.0", "Tuberculosis of lung"
    )


def test_rxterms_rxnorm_identifiers_and_strengths_are_distinct():
    fetch, _ = recorded([
        1, ["Drug A (Oral)"] ,
        {"STRENGTHS_AND_FORMS": [["10 mg Tab"]], "RXCUIS": [[["111"]]], "SXDG_RXCUI": ["222"]},
        [["Drug A (Oral)"]],
    ])

    result = search("rxterms", "drug a", fetch=fetch)[0]

    assert result.key == result.display == "Drug A (Oral)"
    assert result.code is None
    assert result.strengths_and_forms == ("10 mg Tab",)
    assert result.rxcuis == (("111",),)
    assert result.rxnorm_id == "222"


def test_optional_rxterms_fields_may_be_missing_or_null():
    for extras in (
        None,
        {"STRENGTHS_AND_FORMS": [None], "RXCUIS": [None], "SXDG_RXCUI": [None]},
    ):
        fetch, _ = recorded([1, ["Drug A"], extras, [["Drug A"]]])
        result = search("rxterms", "drug a", fetch=fetch)[0]
        assert result.strengths_and_forms == result.rxcuis == ()
        assert result.rxnorm_id is None


def test_empty_result_is_valid():
    fetch, _ = recorded([0, [], None, []])
    assert search("icd10cm", "no-match", fetch=fetch) == ()


@pytest.mark.parametrize("payload", [None, [], [1, ["x"], None, []], [1, ["x"], {}, [["display"]]]])
def test_malformed_result_raises_and_is_not_cached(payload):
    fetch, calls = recorded(payload)
    for _ in range(2):
        with pytest.raises(ClinicalTableError):
            search("icd10cm", "bad", fetch=fetch)
    assert len(calls) == 2


@pytest.mark.parametrize(("table", "payload"), [
    ("conditions", [1, ["C123"], {"icd10cm": [[{"code": 1, "name": "bad"}]]}, [["Eczema"]]]),
    ("conditions", [1, ["C123"], {"icd10cm": []}, [["Eczema"]]]),
    ("rxterms", [1, ["Drug A"], {"SXDG_RXCUI": [1]}, [["Drug A"]]]),
    ("rxterms", [1, ["Drug A"], {"RXCUIS": [[[1]]]}, [["Drug A"]]]),
    ("rxterms", [1, ["Drug A"], {"RXCUIS": [False]}, [["Drug A"]]]),
])
def test_malformed_optional_fields_still_raise(table, payload):
    fetch, calls = recorded(payload)
    with pytest.raises(ClinicalTableError):
        search(table, "bad", fetch=fetch)
    assert len(calls) == 1


def test_network_failure_is_not_cached():
    calls = 0

    def fail(url, timeout):
        nonlocal calls
        calls += 1
        raise TimeoutError("timed out")

    for _ in range(2):
        with pytest.raises(ClinicalTableError):
            search("conditions", "eczema", fetch=fail)
    assert calls == 2


def test_success_is_cached_within_ttl():
    fetch, calls = recorded([0, [], None, []])

    assert search("icd10cm", "rare", fetch=fetch) == ()
    assert search("icd10cm", "rare", fetch=fetch) == ()
    assert len(calls) == 1


def test_search_validates_term_and_limit_before_fetch():
    fetch, calls = recorded([0, [], None, []])
    with pytest.raises(ValueError):
        search("conditions", "  ", fetch=fetch)
    with pytest.raises(ValueError):
        search("conditions", "eczema", limit=11, fetch=fetch)
    with pytest.raises(ValueError):
        search("conditions", "x" * 121, fetch=fetch)
    assert calls == []
