"""Provider pre-visit summary (SPEC §3[G]). The LLM writes only the HPI; every other line is built in code."""
from app.intake_form import load_intake_form
from app.llm import complete
from app.models import (
    ChatRef, CitedSentence, ClinicalFact, Contradiction, Gap, Model, Provenance, RedFlagResult,
    SourceMessage, SummarizerIn, SummarizerOut, Summary, SummaryField,
)

HPI = "subjective.presenting_concern.history_of_present_illness"
S_SECTIONS = ("chief_complaint.", "subjective.", "review_of_systems.")
QUESTIONS = "patient_notes.patient_questions_and_goals"
AI_SUGGESTED = "patient_notes.conditions_researched_or_ai_suggested"
MEASUREMENTS = "patient_notes.patient_reported_measurements_and_results"
# The one S field that may hold relatives' facts.
FAMILY_HISTORY = "subjective.treatment_and_background.family_history"
NOTE_ONLY = ("patient_question", "goal", "provider_preference")


class HPIOut(Model):
    sentences: list[CitedSentence]


def _cite(fact: ClinicalFact, label: str = "") -> CitedSentence:
    """The patient's own words, verbatim."""
    quotes = " / ".join(f'"{q}"' for q in dict.fromkeys(e.quote for e in fact.evidence))
    return CitedSentence(text=label + quotes, fact_ids=[fact.id])


def _note(fact: ClinicalFact) -> tuple[str, CitedSentence] | None:
    who = "" if fact.subject == "self" else f" ({fact.subject})"
    no = "not " if fact.negated else ""
    if fact.asserted_by == "ai_suggestion":
        if fact.category != "condition":
            return None
        return AI_SUGGESTED, _cite(fact, f"AI-suggested, not diagnosed{who}: {no}{fact.name}: ")
    if fact.category == "condition" and fact.subject == "hypothetical":
        return AI_SUGGESTED, _cite(fact, f"Researched by patient, not diagnosed: {fact.name}: ")
    if fact.category in NOTE_ONLY:
        return QUESTIONS, _cite(fact, f"{fact.category.replace('_', ' ').capitalize()}{who}: ")
    if fact.category in ("self_reported_measurement", "reported_result") and fact.subject == "self":
        value = f" {fact.attributes.value}" if fact.attributes.value else ""
        return MEASUREMENTS, _cite(fact, f"Patient-reported: {no}{fact.name}{value}: ")
    return None


def run_summarizer(input: SummarizerIn) -> SummarizerOut:
    current = [f for f in input.facts if f.superseded_by is None]
    # The only facts allowed into S.
    own = [
        f for f in current
        if f.subject == "self" and f.asserted_by != "ai_suggestion" and f.category not in NOTE_ONLY
    ]
    hpi = []
    if own:
        allowed = {f.id for f in own}
        out = complete("summarizer", SummarizerIn(facts=own), HPIOut)
        hpi = [s for s in out.sentences if s.text.strip() and set(s.fact_ids) <= allowed]

    relatives = [
        _cite(f, f"{f.subject.removeprefix('family:').capitalize()}, {'no ' if f.negated else ''}{f.name}: ")
        for f in current
        if f.subject.startswith("family:") and f.asserted_by != "ai_suggestion"
        and f.category not in NOTE_ONLY and FAMILY_HISTORY in f.field_ids
    ]
    notes = [n for f in current if (n := _note(f))]
    subjective, patient_notes = [], []
    for field_id in load_intake_form().target_field_ids():
        if field_id == HPI:
            sentences = hpi
        elif field_id.startswith(S_SECTIONS):
            ros = field_id.startswith("review_of_systems.")
            sentences = [
                _cite(f, f"{'Negative' if f.negated else 'Positive'}: {f.name}: " if ros else "")
                for f in own if field_id in f.field_ids
            ]
            if field_id == FAMILY_HISTORY:
                sentences += relatives
        else:
            sentences = [s for target, s in notes if target == field_id]
        if sentences:
            bucket = subjective if field_id.startswith(S_SECTIONS) else patient_notes
            bucket.append(SummaryField(field_id=field_id, sentences=sentences))
    return SummarizerOut(subjective=subjective, patient_notes=patient_notes)


def build_summary(
    out: SummarizerOut,
    messages: list[SourceMessage],
    open_gaps: list[Gap],
    contradictions: list[Contradiction],
    red_flags: list[RedFlagResult],
) -> Summary:
    """`messages` are the processed ones; they give the data provenance."""
    chats = {
        (m.source, m.chat_id): ChatRef(source=m.source, chat_id=m.chat_id, chat_title=m.chat_title)
        for m in messages
    }
    times = [m.timestamp for m in messages if m.timestamp]
    return Summary(
        **dict(out),
        open_gaps=open_gaps,
        contradictions=contradictions,
        red_flags=[r for r in red_flags if r.flag_class != "none"],
        provenance=Provenance(
            chats=list(chats.values()),
            date_from=min(times, default=None),
            date_to=max(times, default=None),
        ),
    )
