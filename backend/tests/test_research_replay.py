import json

import pytest

from app.agents.question_gen import ResearchReplay, _research
from app.tools import clinical_tables


def test_clinical_table_replay_is_scoped_to_topic(monkeypatch):
    def forbid_network(*args, **kwargs):
        pytest.fail("Clinical table replay attempted a network request")

    monkeypatch.setattr(clinical_tables, "urlopen", forbid_network)
    replay = ResearchReplay.model_validate_json(json.dumps({
        "search_results": {f"{topic} symptoms history": [] for topic in ("rash", "itching", "acne")},
        "pages": {},
        "clinical_table_response": {
            "rash": '[1, ["a"], null, [["First synthetic term"]]]',
            "itching": '[1, ["b"], null, [["Second synthetic term"]]]',
        },
    }))

    assert _research("rash", settings=None, budget=None, replay=replay) == ({}, ["First synthetic term"])
    assert _research("itching", settings=None, budget=None, replay=replay) == ({}, ["Second synthetic term"])
    with pytest.raises(ValueError, match="No clinical table replay for topic acne"):
        _research("acne", settings=None, budget=None, replay=replay)
