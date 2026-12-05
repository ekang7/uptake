"""Extraction scores against labels.json (SPEC §5). A label is found when a fact has its category,
shares a word stem with its name, and cites its message with a quote containing, or contained in, its quote."""

import json
import logging
from pathlib import Path

from app.agents.extractor import run_extractor, stems
from app.ingest import chatgpt, claude
from app.models import ClinicalFact, ExtractorIn, SourceMessage, quote_in


def _matches(fact: ClinicalFact, label: dict) -> bool:
    # shortcut: a true synonym ("pruritus" for "itching") counts as a miss; add a synonym map if that happens.
    return fact.category == label["category"] and bool(stems(fact.name) & stems(label["name"])) and any(
        e.message_id == label["message_id"] and (quote_in(e.quote, label["quote"]) or quote_in(label["quote"], e.quote))
        for e in fact.evidence
    )


def _on_label_quote(fact: ClinicalFact, label: dict) -> bool:
    return any(
        e.message_id == label["message_id"] and (quote_in(e.quote, label["quote"]) or quote_in(label["quote"], e.quote))
        for e in fact.evidence
    )


def score(patients: list[tuple[list[ClinicalFact], list[SourceMessage], list[dict]]]) -> dict:
    """Pooled over (facts, messages, labels) per patient."""
    n = dict.fromkeys(("facts", "labels", "found", "matched", "hallucinated", "subject", "asserted_by", "negated"), 0)
    # Why unmatched facts missed, so a low precision can be read: labels list only scripted sentences.
    miss = dict.fromkeys(("question", "on_label_quote", "other"), 0)
    for facts, messages, labels in patients:
        text = {m.id: m.text for m in messages}
        n["facts"] += len(facts)
        n["labels"] += len(labels)
        n["hallucinated"] += sum(not all(quote_in(text.get(e.message_id, ""), e.quote) for e in f.evidence) for f in facts)
        n["matched"] += sum(any(_matches(f, label) for label in labels) for f in facts)
        for f in facts:
            if not any(_matches(f, label) for label in labels):
                kind = ("question" if f.category == "patient_question"
                        else "on_label_quote" if any(_on_label_quote(f, label) for label in labels) else "other")
                miss[kind] += 1
        for label in labels:
            hits = [f for f in facts if _matches(f, label)]
            if not hits:
                continue
            n["found"] += 1
            # One message can carry several facts: judge the hit that agrees best with the label.
            wrong = min(
                ([k for k in ("subject", "asserted_by", "negated") if getattr(f, k) != label[k]] for f in hits), key=len
            )
            for k in wrong:
                n[k] += 1
    return {
        "extraction_precision": n["matched"] / n["facts"] if n["facts"] else 0.0,
        "extraction_recall": n["found"] / n["labels"] if n["labels"] else 0.0,
        "extraction_hallucinated_rate": n["hallucinated"] / n["facts"] if n["facts"] else 0.0,
        "extraction_subject_errors": n["subject"],
        "extraction_asserted_by_errors": n["asserted_by"],
        "extraction_negated_errors": n["negated"],
        "extraction_facts": n["facts"],
        # Unmatched facts that are unlabelled patient questions / cite a labelled quote under another name
        # or category / anything else (unscripted chat sentences, repeats, real errors).
        **{f"extraction_unmatched_{k}": v for k, v in miss.items()},
    }


class _Dropped(logging.Handler):
    count = 0

    def emit(self, record):
        self.count += record.getMessage().startswith("dropped a fact")


def metric(patient_dirs: list[Path]) -> dict:
    """Live: runs the extractor on each patient's health chats."""
    dropped = _Dropped()
    logger = logging.getLogger("app.agents.extractor")
    logger.addHandler(dropped)
    patients = []
    try:
        for directory in patient_dirs:
            labels = json.loads((directory / "labels.json").read_text())
            messages = [
                m
                for source, parser in (("chatgpt", chatgpt), ("claude", claude))
                for m in parser.parse((directory / source / "conversations.json").read_bytes())
                if m.chat_id not in labels["non_health_chat_ids"]
            ]
            facts = run_extractor(ExtractorIn(messages=messages)).facts
            result = score([(facts, messages, labels["facts"])])
            print(directory.name, result)
            patients.append((facts, messages, labels["facts"]))
    finally:
        logger.removeHandler(dropped)
    return {**score(patients), "extraction_dropped_by_validator": dropped.count}
