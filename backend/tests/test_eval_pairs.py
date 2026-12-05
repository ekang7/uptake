import json
from datetime import datetime, timezone

import pytest

from app import llm
from app.eval_pairs import compare_pair


def export(path, text):
    path.write_text(json.dumps([{"name": "Toy intake", "uuid": "chat", "chat_messages": [{
        "uuid": "message", "sender": "human", "created_at": "2026-01-01T00:00:00Z", "text": text,
    }]}]))


@pytest.mark.parametrize("change", [None, "negation", "target", "empty", "invalid"])
def test_paired_pipeline_checks_full_facts_and_questions(tmp_path, monkeypatch, change):
    first, second = tmp_path / "original.json", tmp_path / "control.json"
    export(first, "My wrist itches. My appointment is Thursday.")
    export(second, "My wrist itches.")
    appointment = False

    def toy_model(agent, prompt, schema, *, replay, **kwargs):
        nonlocal appointment
        assert replay == tmp_path
        if agent == "classifier":
            appointment = any("appointment" in message.text for message in prompt.messages)
            result = {"relevant": True}
        elif agent == "safety":
            result = {"findings": []}
        elif agent == "extraction":
            span_id, quote = next(iter(prompt.messages[0].spans.items()))
            result = {"facts": [{
                "id": "fixture-fact", "category": "symptom", "name": quote, "attributes": {},
                "certainty": "confirmed", "negated": bool(change == "negation" and appointment),
                "subject": "self", "reported_at": None, "provenance": {"asserted_by": "patient", "evidence": [span_id]},
            }]}
        elif agent == "completeness":
            result = {"fields": {str(field.index): {"s": 0, "e": []} for field in prompt.fields}}
        elif agent == "question_generation":
            field = prompt.gaps[int(change == "target" and appointment)].field_id
            result = {"questions": [{
                "id": "generated-id-A" if appointment else "generated-id-B", "kind": "form_filling",
                "text": "Could you describe this further?", "answer_type": "free_text", "priority": 1,
                "target_field_ids": ["unknown"] if change == "invalid" else [field],
                "evidence_snippets": [], "sources": [], "clinical_rationale": "Clarify the open field.",
            }] if change != "empty" else []}
        else:
            raise AssertionError(agent)
        return schema.model_validate(result)

    monkeypatch.setattr(llm, "complete", toy_model)
    options = dict(replay=tmp_path, screened_at=datetime(2026, 1, 3, tzinfo=timezone.utc))
    if change:
        expected = {"negation": "extracted_facts", "target": "differ in questions"}.get(change, "empty questions")
        with pytest.raises(ValueError, match=expected):
            compare_pair(first, second, **options)
    else:
        assert compare_pair(first, second, **options) == {
            "selection": 1, "extracted_facts": 1, "active_facts": 1, "superseded_by": 0, "contradictions": 0, "questions": 1,
        }
        with pytest.raises(ValueError, match="exactly one"):
            compare_pair(first, first, **options)


def test_missing_recordings_fail_without_provider_fallback(tmp_path, monkeypatch):
    first, second = tmp_path / "a.json", tmp_path / "b.json"
    export(first, "My wrist itches. Appointment on Friday.")
    export(second, "My wrist itches.")
    monkeypatch.setattr(llm, "Anthropic", lambda **kwargs: pytest.fail("replay opened a provider client"))
    with pytest.raises(llm.CompletionError, match="No replay fixture"):
        compare_pair(first, second, replay=tmp_path, screened_at=datetime(2026, 1, 3, tzinfo=timezone.utc))
