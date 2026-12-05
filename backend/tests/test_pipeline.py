from datetime import UTC, datetime

import pytest

from app import llm
from app.models import SessionState, SourceMessage
from app.pipeline import ConversationId, process_selection, review_conversations


def message(id, source="pasted", role="user", text="I have an itchy spot.", chat_id="shared"):
    return SourceMessage(
        id=id, source=source, chat_id=chat_id, chat_title=id, role=role, timestamp=None, text=text,
    )


def candidate(message, *, quote=None, span_id=None, **overrides):
    record = {
        "id": "candidate", "category": "symptom", "name": "itchy spot", "attributes": {},
        "negated": False, "subject": "self", "asserted_by": "patient", "certainty": "confirmed",
        "reported_at": None,
        **overrides,
    }
    if span_id is None:
        record["evidence"] = [{"chat_id": message.chat_id, "message_id": message.id, "quote": quote or message.text}]
    else:
        record["provenance"] = {"asserted_by": record.pop("asserted_by"), "evidence": [span_id]}
    return record


def test_pipeline_processes_only_selected_conversations_and_screens_first(monkeypatch):
    first = message("user-pasted")
    reply = message("assistant-pasted", role="assistant")
    second = message("user-claude", source="claude")
    deselected = message("user-chatgpt", source="chatgpt")
    unrelated = message("unrelated", chat_id="unrelated")
    calls = []

    def complete(agent, input, output_type, **kwargs):
        if agent == "classifier":
            calls.append((agent, input.title))
            raw = {"relevant": input.title != "unrelated"}
        elif agent == "safety":
            calls.append((agent, input.message.id))
            assert input.previous_message == (first if input.message == reply else None)
            raw = {"findings": []}
        elif agent == "extraction":
            calls.append((agent, [item.id for item in input.messages]))
            raw = {"facts": [candidate(input.messages[0], span_id="s1"), candidate(deselected, span_id="unoffered")]}
        else:
            calls.append((agent, [fact.evidence[0].message_id for fact in input.facts]))
            raw = {"duplicates": [], "contradictions": []}
        return output_type.model_validate(raw)

    monkeypatch.setattr(llm, "complete", complete)
    review = review_conversations([first, second, deselected, reply, unrelated])
    assert [chat.relevant for chat in review] == [True, True, True, False]
    invalid = ConversationId(source="claude", chat_id="missing")
    for identity in (invalid, review[-1].identity):
        with pytest.raises(ValueError, match="reviewed, relevant"):
            process_selection(review, [identity])
    assert process_selection(review, []).state == SessionState.SCREENED

    result = process_selection(review, [review[1].identity, review[0].identity])
    assert result.state == SessionState.EXTRACTED
    assert result.messages == [first, reply, second]
    assert len(result.extraction.raw_records) == 4
    assert [fact.evidence[0].message_id for fact in result.reconciliation.facts] == [first.id, second.id]
    assert calls == [
        ("classifier", first.id), ("classifier", second.id),
        ("classifier", deselected.id), ("classifier", unrelated.id),
        ("safety", first.id), ("safety", reply.id), ("safety", second.id),
        ("extraction", [first.id, reply.id]), ("extraction", [second.id]),
        ("reconciliation", [first.id, second.id]),
    ]


@pytest.mark.parametrize("invalid", [False, True])
def test_acute_or_invalid_safety_halts_the_pipeline(monkeypatch, invalid):
    acute = message("acute", text="My face is drooping.")
    other = message("other", chat_id="next-chat")
    calls = []

    def complete(agent, input, output_type, **kwargs):
        assert agent == "safety"
        calls.append(input.message.id)
        return output_type(findings=[
            {"category": "stroke", "status": "escalated", "quote": "invented" if invalid else acute.text}
        ] if input.message == acute else [])

    class Relevant:
        def classify(self, messages):
            return True

    monkeypatch.setattr(llm, "complete", complete)
    review = review_conversations([acute, other], classifier=Relevant())
    selected = [chat.identity for chat in review]
    screened_at = datetime(2026, 11, 4, tzinfo=UTC)
    if invalid:
        with pytest.raises(llm.CompletionError, match="evidence quote did not match"):
            process_selection(review, selected, screened_at=screened_at)
        assert calls == [acute.id]
    else:
        result = process_selection(review, selected, screened_at=screened_at)
        assert calls == [acute.id, other.id]
        assert result.state == SessionState.ESCALATED
        assert result.messages == [acute, other]
        assert result.safety.flags[0].evidence.model_dump() == {
            "chat_id": acute.chat_id, "message_id": acute.id, "quote": acute.text,
        }
        assert result.escalation and result.extraction is None and result.reconciliation is None
