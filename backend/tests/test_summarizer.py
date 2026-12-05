import re
from datetime import UTC, datetime

from app import llm
from app.agents.summarizer import (
    FAMILY_HISTORY,
    HPI,
    SummarizationInput,
    run_summarization,
)
from app.intake_form import IntakeForm, load_intake_form
from app.models import ClinicalFact, FactEvidence, Gap, SafetyFlag, SourceMessage
from app.outputs import IntakeOutput
from app.outputs.render import render_json, render_pdf


def observation(id, quote, *, category="symptom", subject="self", asserted_by="patient",
                role="user", day=1, negated=False, attributes=None):
    stamp = datetime(2026, 8, day, tzinfo=UTC)
    message = SourceMessage(
        id=id, chat_id="intake", source="pasted", chat_title="Synthetic intake",
        role=role, timestamp=stamp, text=quote,
    )
    evidence = FactEvidence(chat_id=message.chat_id, message_id=id, quote=quote)
    fact = ClinicalFact(
        id=id, category=category, name="rash", subject=subject, asserted_by=asserted_by,
        certainty="confirmed", negated=negated, attributes=attributes or {},
        reported_at=stamp, evidence=[evidence],
    )
    return fact, message


def test_cited_output_and_exports(monkeypatch):
    chief_field = "chief_complaint.primary_dermatology_concern"
    ros_field = "review_of_systems.pertinent_positives_and_negatives.systemic_symptoms"
    facts, messages = map(list, zip(
        observation("early", "My rash burns (4/10).", attributes={"severity_0_10": 4}),
        observation("late", "My rash burns (7/10).", day=3, attributes={"severity_0_10": 7}),
        observation("negative", "I have no fever.", negated=True),
        observation("relative", "My sister has a rash.", subject="family:sister", category="family_history"),
        observation("hypothetical", "Imagine I had a rash.", subject="hypothetical"),
        observation("ai", "Possibly eczema.", category="condition", asserted_by="ai_suggestion",
                    role="assistant"),
        observation("assistant", "You mentioned a rash.", role="assistant"),
        observation("reading", "My scale said 160 lb.", category="self_reported_measurement"),
        observation("question", "What should I ask at the visit?", category="patient_question"),
        observation("preference", "I would prefer a female dermatologist.", category="provider_preference"),
        observation("result", "They told me the test was normal.", category="reported_result"),
        observation("ambiguous", "My neck itches."),
    ))
    invalid, message = observation("invalid", "The quote I supplied.")
    facts.append(invalid)
    messages.extend([message.model_copy(update={"text": "The actual quote."}), messages[-1]])
    supplemental, message = observation("other-quote", "The burning came back.")
    facts[0].evidence.extend(supplemental.evidence)
    messages.append(message)
    facts[0].observed_at = messages[0].timestamp
    by_id = {fact.id: fact for fact in facts}
    form = load_intake_form()

    def synthetic_completion(agent, prompt, output_type, **kwargs):
        assert agent == "summarization"
        assert kwargs["strict_tool"] and kwargs["prompt_name"] == "summarizer_pairs"
        field_keys = {field: key for key, field in prompt.fields.items()}
        quotes = {item.quote: item.index for fact in prompt.facts for item in fact.evidence}
        expected = {item.quote for id in ("early", "late", "negative") for item in by_id[id].evidence}
        assert set(quotes) == expected
        assert FAMILY_HISTORY not in field_keys and not set(form.clinician_only).intersection(field_keys)
        early, late, negated = [quotes[by_id[id].evidence[0].quote] for id in ("early", "late", "negative")]
        refs = [(chief_field, early), (chief_field, negated), (ros_field, negated),
                (HPI, early), (HPI, late), (HPI, -2), (HPI, 999), (HPI, early)]
        return output_type(selections=[{"field": int(field_keys[field]), "evidence": index} for field, index in refs]
                                      + [{"field": 999, "evidence": late}])

    monkeypatch.setattr(llm, "complete", synthetic_completion)
    output = run_summarization(SummarizationInput(
        facts=facts, messages=messages,
        open_gaps=[Gap(field_id=HPI, reason="vague", current_evidence=invalid.evidence)],
        red_flags=[
            SafetyFlag(category="chest_pain", status="escalated", evidence=invalid.evidence[0]),
            SafetyFlag(category="stroke", status="escalated", evidence=FactEvidence(
                chat_id="followup", message_id="new", quote="New screened message.",
            )),
            SafetyFlag(category="physical_emergency", status="escalated", evidence=by_id["ambiguous"].evidence[0]),
            SafetyFlag(category="chest_pain", status="historical", evidence=by_id["early"].evidence[0]),
        ],
        contradictions=[("early", "late"), ("late", "early"), ("early", "missing"), ("early", "ai")],
    ))
    fields = {field.field_id: field.content for field in output.summary.fields}
    assert list(fields) == list(form.leaf_fields)
    assert all(fields[field_id] is None for field_id in form.leaf_fields if field_id not in form.target_fields)
    assert fields[chief_field][0].text == messages[0].text
    assert fields[ros_field][0].fact_ids == ["negative"]
    assert [item.fact_ids for item in fields[HPI]] == [["early"], ["late"]]
    assert fields[FAMILY_HISTORY][0].fact_ids == ["relative"]
    assert fields[FAMILY_HISTORY][0].text == 'Patient reports family history (sister): “My sister has a rash.”'
    assert output.summary.ambiguous_evidence_fact_count == 1
    assert [(flag.status, flag.evidence) for flag in output.summary.red_flags] == [
        ("escalated", None), ("escalated", None), ("escalated", None),
        ("historical", by_id["early"].evidence[0]),
    ]
    sources = {fact.id: fact.evidence for fact in output.facts}
    transcript = {(message.chat_id, message.id): message.text for message in messages}
    for sentence in fields[HPI]:
        for fact_id in sentence.fact_ids:
            assert any(evidence.quote in sentence.text for evidence in sources[fact_id])
            for evidence in sources[fact_id]:
                assert evidence.quote in transcript[evidence.chat_id, evidence.message_id]
    assert output.summary.contradictions[0].fact_ids == ["early", "late"]
    assert len(output.summary.contradictions) == 1
    assert output.summary.open_gaps[0].current_evidence == []
    assert output.summary.provenance[0].last_message_at == messages[1].timestamp
    assert [row.value for row in output.timeline] == ["Reported present", "Absent", "Reported present"]
    assert [row.severity for row in output.timeline] == [4, None, 7]
    assert [row.date_kind for row in output.timeline] == ["observed", "reported", "reported"]
    view = output.patient_view
    assert view.concerns == fields[HPI]
    assert view.ai_suggestions_and_researched_conditions[0].text.startswith("AI-suggested condition")
    assert view.questions_and_goals[0].text.startswith("Patient question or goal")
    assert view.questions_and_goals[1].text.startswith("Provider preference")
    assert len(view.patient_reported_measurements_and_results) == 2
    assert all(item.text.startswith("Patient-reported") for item in view.patient_reported_measurements_and_results)

    assert IntakeOutput.model_validate_json(render_json(output)) == output
    pdf = render_pdf(output)
    assert pdf.startswith(b"%PDF-1.4")
    assert b"My rash burns \\(4/10\\)." in pdf
    assert b"Patient-reported measurement or result" in pdf
    assert b"Conversations used" in pdf
    assert b"The burning came back." in pdf
    assert b"Source could not be verified" in pdf
    assert b"New screened message." not in pdf
    assert b"Facts omitted due to ambiguous sources: 1" in pdf
    assert br"2026-08-03 \(reported\)" in pdf
    assert b"Symptom timeline" in pdf
    xref = int(re.search(rb"startxref\n(\d+)", pdf)[1])
    assert pdf[xref:].startswith(b"xref\n")
    offsets = re.findall(rb"(\d{10}) 00000 n", pdf[xref:])
    assert len(offsets) >= 7
    for index, offset in enumerate(offsets, start=1):
        assert pdf[int(offset):].startswith(f"{index} 0 obj\n".encode())


def test_empty_input_and_implicit_clinician_sections(monkeypatch):
    def no_completion(*args, **kwargs):
        raise AssertionError("Empty intake should render offline")

    monkeypatch.setattr(llm, "complete", no_completion)
    form = IntakeForm(name="test", clinician_only=[], sections={
        "objective": {"findings": "str"}, "assessment": "str", "plan": "str",
    })
    output = run_summarization(SummarizationInput(facts=[], messages=[]), form=form)
    assert [field.content for field in output.summary.fields] == [None, None, None]
    assert not output.timeline


def test_replay_uses_typed_selections_and_real_prompt(tmp_path, monkeypatch):
    from app.agents.summarizer import SummaryPromptInput, SummarySelections

    fact, message = observation("early", "My rash burns.")
    form = IntakeForm(name="test", clinician_only=[], sections={
        "subjective": {"presenting_concern": {"history_of_present_illness": "str"}},
    })
    request = SummaryPromptInput(fields=[HPI], facts=[fact])
    prompt = (llm.ROOT / "prompts" / "summarizer.md").read_text(encoding="utf-8")
    key = llm._hash(llm._json([
        "summarization", llm._hash(prompt), llm._hash(llm._json(request.model_dump(mode="json"))),
        SummarySelections.model_json_schema(),
    ]))
    (tmp_path / f"{key}.json").write_text(llm._json({
        "model": "synthetic",
        "output": {"selections": [
            {"field_id": HPI, "fact_id": fact.id, "evidence": fact.evidence[0].model_dump()},
        ]},
    }), encoding="utf-8")
    monkeypatch.setattr(llm, "write_run_metadata", lambda *args: None)
    output = run_summarization(
        SummarizationInput(facts=[fact], messages=[message]), replay=tmp_path, form=form,
    )
    assert output.patient_view.concerns[0].fact_ids == [fact.id]
    assert message.text in output.patient_view.concerns[0].text

def test_large_summary_uses_bounded_numeric_selections_with_original_provenance(monkeypatch):
    facts, messages = map(list, zip(*(observation(f"rich-{i}", f"My skin felt rough on day {i}."
                                                   + " Repeated source details." * 15)
                                     for i in range(80))))
    fact, msg = observation("reported", "My clinician mentioned a reaction.", asserted_by="clinician_reported")
    facts.append(fact)
    messages.append(msg)
    chief = "chief_complaint.primary_dermatology_concern"
    form = load_intake_form()

    def select(agent, request, output, **options):
        assert options["strict_tool"] and "tool_schema" not in options
        wire_schema = llm.transform_schema(output)
        ref = wire_schema["$defs"]["SummaryReference"]
        assert set(ref["required"]) == {"field", "evidence"} and not ref["additionalProperties"]
        assert all(item["type"] == "integer" and "enum" not in item for item in ref["properties"].values())
        fields = {name: int(key) for key, name in request.fields.items()}
        clinician = request.facts[-1].evidence[0].index
        refs = [(fields[chief], clinician), (fields[HPI], clinician), (fields[HPI], 79)]
        refs.extend((fields[HPI], index) for index in range(10))
        return output(selections=[{"field": field, "evidence": index} for field, index in refs])

    monkeypatch.setattr(llm, "complete", select)
    rendered = run_summarization(SummarizationInput(facts=facts, messages=messages), form=form)
    fields = {field.field_id: field.content for field in rendered.summary.fields}
    assert not fields[chief]
    assert [item.fact_ids for item in fields[HPI]] == [["reported"], ["rich-79"], *[[f"rich-{i}"] for i in range(6)]]
    assert fields[HPI][0].text == f'Patient recalls a clinician saying: “{msg.text}”'
    assert messages[79].text in fields[HPI][1].text
    assert all(fields[key] is None for key in form.leaf_fields if key not in form.target_fields)

def test_prior_indexed_summary_replays_with_original_positions(tmp_path):
    from app.agents.summarizer import IndexedQuote, IndexedSelections, IndexedSummaryFact, IndexedSummaryInput

    fact, message = observation("past", "My skin itches.")
    form = IntakeForm(name="toy", clinician_only=[], sections={
        "subjective": {"presenting_concern": {"history_of_present_illness": "str"}},
    })
    wire = IndexedSummaryInput(fields={"0": HPI}, facts=[IndexedSummaryFact(
        **fact.model_dump(exclude={"id", "evidence"}), id="0", evidence=[IndexedQuote(index=0, quote=message.text)],
    )])
    prompt = (llm.ROOT / "prompts/summarizer_refs.md").read_text()
    key = llm._replay_key("summarization", llm._hash(prompt), llm._hash(llm._json(wire.model_dump(mode="json"))),
                          IndexedSelections.model_json_schema())
    (tmp_path / f"{key}.json").write_text(llm._json({"model": "toy", "output": {"fields": {"0": {"0": 0}}}}))
    result = run_summarization(SummarizationInput(facts=[fact], messages=[message]), replay=tmp_path, form=form)
    assert result.patient_view.concerns[0].fact_ids == [fact.id]
