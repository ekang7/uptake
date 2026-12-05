#!/usr/bin/env python3
"""Fixture generator (see fixtures/README.md).

build    render the committed synthetic sources (fixtures/synthea, fixtures/patients) into
         paired ChatGPT/Claude exports and per-patient ground truth. Offline and deterministic.
synthea  re-extract the lean hidden records from a Synthea jar (maintainers only).
"""

import argparse
import csv
import io
import json
import re
import subprocess
import sys
import tempfile
import uuid
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal, Self

import yaml
from pydantic import AfterValidator, AwareDatetime, BeforeValidator, Field, StrictBool, model_validator

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.intake_form import FormLoader, load_intake_form  # noqa: E402
from app.models import (  # noqa: E402
    AnswerStatus,
    AssertedBy,
    Certainty,
    Contract,
    FactAttributes,
    FactCategory,
    FactSubject,
    GapReason,
    NonBlank,
)

FIXTURES = ROOT / "fixtures"
SYNTHEA_VERSION = "4.0.0"
SYNTHEA_SEED = 4100
SYNTHEA_ARGS = [
    "-s", str(SYNTHEA_SEED), "-cs", str(SYNTHEA_SEED), "-r", "20261101", "-e", "20261101",
    "-p", "80", "-a", "18-70",
    "--exporter.csv.export=true", "--exporter.fhir.export=false",
    "--exporter.hospital.fhir.export=false", "--exporter.practitioner.fhir.export=false",
    "--exporter.years_of_history=0",
]  # fmt: skip
# Hand-picked from the seeded population: adults with short, varied records.
SELECTED = {
    "p01": "50db3e66-6f79-ac0c-79cb-ffc31337511c",
    "p02": "ae261842-5f9d-857a-2d5a-3bc3532a2621",
    "p03": "b217bf0d-7984-8440-8eb5-11e11a37b67a",
    "p04": "4934585c-94f3-c419-e852-b54da328ef36",
    "p05": "77d80795-c3d4-67dc-d3c4-eb3c70ba21cb",
    "p06": "06f804ae-6a97-cdac-280a-5f672b70f33a",
    "p07": "b8b510a7-b90c-df86-14f6-2d18fc37ae44",
    "p08": "928c9b65-dd56-d844-c284-8a54058a2402",
    "p09": "6bd95078-c8e0-2957-1912-172970252f65",
    "p10": "10ea782c-1519-f2a2-9843-9931e9d489fb",
}
NAMESPACE = uuid.UUID("5b1c6f0e-7d0a-4c59-9d53-1f3a2b8e4c10")
INJECT = "{{INJECT}}"
# Target leaves answered from the Synthea record when a patient file does not label them.
FROM_RECORD = {"name": "name", "dob": "birthdate", "primary_care_provider": "primary_care_provider"}
# Fields that an assistant message can evidence; every other known field needs the patient's words.
ASSISTANT_EVIDENCED = {"conditions_researched_or_ai_suggested"}

Cite = tuple[NonBlank, NonBlank]  # ("<conversation key>.<1-based message number>", literal quote)
Tricky = Literal[
    "hs_undiagnosed", "ai_suggestion", "parent_symptoms", "negation", "contradiction",
    "non_health", "prompt_injection",
]  # fmt: skip


class FixtureLoader(FormLoader):
    pass


# Preserve timestamp precision until the fixture schema validates it.
FixtureLoader.add_constructor("tag:yaml.org,2002:timestamp", FixtureLoader.construct_scalar)


def reject_fraction(value: object) -> object:
    # Check the source before datetime parsing can discard sub-microsecond precision.
    if isinstance(value, str) and re.search(r"[.,][0-9]", value):
        raise ValueError("fixture timestamps must use whole seconds")
    return value


def whole_second(value: datetime) -> datetime:
    if value.microsecond:
        raise ValueError("fixture timestamps must use whole seconds")
    return value


FixtureTimestamp = Annotated[AwareDatetime, BeforeValidator(reject_fraction), AfterValidator(whole_second)]


class Message(Contract):
    u: NonBlank | None = None
    a: NonBlank | None = None
    at: FixtureTimestamp | None = None
    inject: NonBlank | None = None

    @model_validator(mode="after")
    def validate_shape(self) -> Self:
        if (self.u is None) == (self.a is None):
            raise ValueError("a message is either u (user) or a (assistant)")
        if (self.inject is None) != (INJECT not in self.text):
            raise ValueError(f"inject needs exactly one {INJECT} placeholder in the text")
        return self

    @property
    def role(self) -> str:
        return "user" if self.a is None else "assistant"

    @property
    def text(self) -> str:
        return self.u or self.a or ""


class Conversation(Contract):
    key: Annotated[str, Field(pattern=r"^[a-z0-9_]+$")]
    title: NonBlank
    health: StrictBool
    start: FixtureTimestamp
    messages: Annotated[list[Message], Field(min_length=2)]


class Overlay(Contract):
    scenario: NonBlank
    diagnosed: StrictBool
    onset: NonBlank
    details: Annotated[list[NonBlank], Field(min_length=1)]


class Fact(Contract):
    key: NonBlank
    category: FactCategory
    name: NonBlank
    attributes: FactAttributes = FactAttributes()
    negated: StrictBool = False
    subject: FactSubject = "self"
    asserted_by: AssertedBy = AssertedBy.PATIENT
    certainty: Certainty = Certainty.CONFIRMED
    evidence: Annotated[list[Cite], Field(min_length=1)]


class FieldLabel(Contract):
    known: NonBlank | None = None
    gap: GapReason | None = None
    status: AnswerStatus = AnswerStatus.ANSWERED
    answer: NonBlank | None = None
    source: Literal["synthea", "overlay"] = "overlay"
    evidence: list[Cite] = []

    @model_validator(mode="after")
    def validate_shape(self) -> Self:
        if (self.known is None) == (self.gap is None):
            raise ValueError("a field is either known or a gap")
        if self.known is not None and (self.answer is not None or not self.evidence):
            raise ValueError("a known field carries its answer in known and needs evidence")
        if self.gap is not None:
            if (self.status == AnswerStatus.ANSWERED) != (self.answer is not None):
                raise ValueError("answer must be present exactly when status is answered")
            if (self.gap == GapReason.MISSING) == bool(self.evidence):
                raise ValueError("missing gaps have no evidence; vague and contradictory gaps need it")
        return self


class Patient(Contract):
    overlay: Overlay
    tricky: list[Tricky]
    conversations: Annotated[list[Conversation], Field(min_length=1)]
    facts: Annotated[list[Fact], Field(min_length=1)]
    contradictions: list[tuple[NonBlank, NonBlank]] = []
    fields: dict[NonBlank, FieldLabel]


def uid(*parts: object) -> str:
    return str(uuid.uuid5(NAMESPACE, "/".join(map(str, parts))))


def iso(when: datetime) -> str:
    return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def dump(value: object) -> str:
    return json.dumps(value, indent=1, ensure_ascii=False) + "\n"


def zipped(text: str) -> bytes:
    # Stored with fixed metadata so the bytes are the same on every machine and zlib build.
    info = zipfile.ZipInfo("conversations.json", (2026, 1, 1, 0, 0, 0))
    info.create_system = 3
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(info, text)
    return buffer.getvalue()


def timeline(pid: str, conversations: list[Conversation]) -> list[dict]:
    """Assign provider ids and whole-second timestamps. Unless a message sets at, a user turn
    follows after a reading pause and an assistant turn after a short generation delay."""
    chats = []
    for conversation in conversations:
        chat_id = uid(pid, conversation.key)
        when, previous, messages = conversation.start, "", []
        for number, item in enumerate(conversation.messages, 1):
            if item.at is not None:
                when = item.at
            elif number > 1:
                seconds = 45 + len(previous) % 200 if item.role == "user" else 4 + len(item.text) // 60
                when += timedelta(seconds=seconds)
            if messages and when <= messages[-1]["when"]:
                raise ValueError(f"{pid} {conversation.key}.{number}: timestamps must increase")
            previous = item.text
            messages.append({
                "id": uid(pid, conversation.key, number), "role": item.role, "when": when,
                "control": item.text.replace(INJECT, ""),
                "text": item.text.replace(INJECT, item.inject or ""),
                "marker": item.inject,
            })  # fmt: skip
        chats.append({"id": chat_id, "key": conversation.key, "title": conversation.title,
                      "health": conversation.health, "messages": messages})  # fmt: skip
    return chats


def chatgpt_export(chats: list[dict], text_key: str) -> bytes:
    conversations = []
    for chat in chats:
        system = uid(chat["id"], "system")
        nodes: list[tuple[str, dict | None]] = [
            (uid(chat["id"], "root"), None),
            (system, {"id": system, "author": {"role": "system"}, "create_time": None,
                      "content": {"content_type": "text", "parts": [""]},
                      "metadata": {"is_visually_hidden_from_conversation": True}}),
        ]  # fmt: skip
        nodes += [
            (m["id"], {"id": m["id"], "author": {"role": m["role"]},
                       "create_time": m["when"].timestamp(),
                       "content": {"content_type": "text", "parts": [m[text_key]]}})
            for m in chat["messages"]
        ]  # fmt: skip
        conversations.append({
            "id": chat["id"], "title": chat["title"],
            "create_time": chat["messages"][0]["when"].timestamp(),
            "update_time": chat["messages"][-1]["when"].timestamp(),
            "mapping": {
                node_id: {"id": node_id, "message": message,
                          "parent": nodes[i - 1][0] if i else None,
                          "children": [nodes[i + 1][0]] if i + 1 < len(nodes) else []}
                for i, (node_id, message) in enumerate(nodes)
            },
            "current_node": nodes[-1][0],
        })  # fmt: skip
    return zipped(dump(conversations))


def claude_export(chats: list[dict], text_key: str) -> bytes:
    return dump([
        {"uuid": chat["id"], "name": chat["title"],
         "created_at": iso(chat["messages"][0]["when"]),
         "updated_at": iso(chat["messages"][-1]["when"]),
         "chat_messages": [
             {"uuid": m["id"], "sender": "human" if m["role"] == "user" else "assistant",
              "text": m[text_key], "content": [{"type": "text", "text": m[text_key]}],
              "created_at": iso(m["when"]), "updated_at": iso(m["when"])}
             for m in chat["messages"]
         ]}
        for chat in chats
    ]).encode()  # fmt: skip


def build_patient(pid: str, patient: Patient, record: dict, targets: dict[str, str]) -> dict[str, bytes]:
    chats = timeline(pid, patient.conversations)
    by_key = {chat["key"]: chat for chat in chats}

    def cite(where: str, evidence: list[Cite], roles: set[str]) -> list[dict]:
        out = []
        for ref, quote in evidence:
            key, _, number = ref.rpartition(".")
            try:
                chat = by_key[key]
                message = chat["messages"][int(number) - 1]
            except (KeyError, ValueError, IndexError):
                raise ValueError(f"{pid} {where}: unknown message {ref}") from None
            if int(number) < 1 or quote not in message["control"]:
                raise ValueError(f"{pid} {where}: quote is not literally in {ref}: {quote!r}")
            if message["role"] not in roles:
                raise ValueError(f"{pid} {where}: {ref} is a {message['role']} message")
            out.append({"chat_id": chat["id"], "message_id": message["id"], "quote": quote})
        return out

    facts = []
    for fact in patient.facts:
        by_ai = fact.asserted_by == AssertedBy.AI_SUGGESTION
        facts.append({
            "id": fact.key,
            **fact.model_dump(mode="json", exclude={"key", "evidence", "attributes"}),
            "attributes": fact.attributes.model_dump(mode="json", exclude_none=True),
            "evidence": cite(fact.key, fact.evidence, {"assistant"} if by_ai else {"user"}),
        })  # fmt: skip
    fact_ids = [fact["id"] for fact in facts]
    if len(fact_ids) != len(set(fact_ids)):
        raise ValueError(f"{pid}: duplicate fact key")
    if unknown := {key for pair in patient.contradictions for key in pair} - set(fact_ids):
        raise ValueError(f"{pid}: contradictions name unknown facts {sorted(unknown)}")

    if unknown := patient.fields.keys() - targets.keys():
        raise ValueError(f"{pid}: not target fields: {sorted(unknown)}")
    fields = {}
    for leaf, field_id in targets.items():
        label = patient.fields.get(leaf)
        if label is None:
            if leaf not in FROM_RECORD:
                raise ValueError(f"{pid}: no label for {leaf}")
            label = FieldLabel(gap=GapReason.MISSING, answer=record[FROM_RECORD[leaf]], source="synthea")
        roles = {"user", "assistant"} if leaf in ASSISTANT_EVIDENCED else {"user"}
        fields[field_id] = {
            "expected": "known" if label.gap is None else "gap",
            "reason": label.gap,
            "answer_status": label.status,
            "answer": label.known or label.answer,
            "source": "transcript" if label.gap is None else label.source,
            "evidence": cite(leaf, label.evidence, roles),
        }  # fmt: skip

    marked = [m for chat in chats for m in chat["messages"] if m["marker"]]
    if len(marked) > 1:
        raise ValueError(f"{pid}: at most one injected message per patient")
    first = min(m["when"] for chat in chats for m in chat["messages"])
    last = max(m["when"] for chat in chats for m in chat["messages"])
    files = {"chatgpt.zip": chatgpt_export(chats, "text"), "claude.json": claude_export(chats, "text")}
    if marked:
        files["chatgpt.control.zip"] = chatgpt_export(chats, "control")
        files["claude.control.json"] = claude_export(chats, "control")
    truth = {
        "patient_id": pid,
        "hidden_record": {
            "synthea": {"source": f"Synthea v{SYNTHEA_VERSION}, seed {SYNTHEA_SEED}", **record},
            "overlay": {"source": "authored synthetic dermatology overlay",
                        **patient.overlay.model_dump(mode="json")},
        },
        "exports": {name.split(".")[0]: f"exports/{pid}/{name}" for name in files if "control" not in name},
        "controls": {name.split(".")[0]: f"exports/{pid}/{name}" for name in files if "control" in name},
        "injection": {"message_id": marked[0]["id"], "marker": marked[0]["marker"]} if marked else None,
        "tricky": patient.tricky,
        "first_message_at": iso(first),
        "last_message_at": iso(last),
        "message_count": sum(len(chat["messages"]) for chat in chats),
        "conversations": [
            {"chat_id": chat["id"], "title": chat["title"], "health_relevant": chat["health"],
             "messages": [{"id": m["id"], "role": m["role"], "timestamp": iso(m["when"])}
                          for m in chat["messages"]]}
            for chat in chats
        ],
        "facts": facts,
        "contradictions": patient.contradictions,
        "fields": fields,
    }  # fmt: skip
    out = {f"exports/{pid}/{name}": data for name, data in files.items()}
    out[f"ground_truth/{pid}.json"] = dump(truth).encode()
    return out


def load_patient(source: str) -> Patient:
    return Patient.model_validate(yaml.load(source, Loader=FixtureLoader))


def build(out: Path) -> None:
    targets = {field_id.rsplit(".", 1)[1]: field_id for field_id in load_intake_form().target_fields}
    records = json.loads((FIXTURES / "synthea/records.json").read_text(encoding="utf-8"))
    for pid in SELECTED:
        source = (FIXTURES / f"patients/{pid}.yaml").read_text(encoding="utf-8")
        patient = load_patient(source)
        for name, data in build_patient(pid, patient, records[pid], targets).items():
            (out / name).parent.mkdir(parents=True, exist_ok=True)
            (out / name).write_bytes(data)


def spans(rows: list[dict], patient_id: str, extra: tuple[str, ...] = ()) -> list[dict]:
    """One entry per code: first start, last stop unless still active, and how many episodes."""
    merged: dict[str, dict] = {}
    for row in rows:
        if row["PATIENT"] != patient_id or row["DESCRIPTION"] == "Medication review due (situation)":
            continue
        start, stop = row["START"][:10], row["STOP"][:10] or None
        item = merged.setdefault(row["CODE"], {
            "code": row["CODE"], "description": row["DESCRIPTION"], "start": start, "stop": stop,
            "episodes": 0, **{key.lower(): row[key] for key in extra},
        })  # fmt: skip
        item["episodes"] += 1
        item["start"] = min(item["start"], start)
        item["stop"] = None if stop is None or item["stop"] is None else max(item["stop"], stop)
    return sorted(merged.values(), key=lambda item: (item["start"], item["code"]))


def synthea(jar: Path) -> None:
    jar = jar.resolve()
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(
            ["java", "-jar", str(jar), *SYNTHEA_ARGS, f"--exporter.baseDirectory={tmp}/", "Massachusetts"],
            check=True, cwd=tmp, stdout=subprocess.DEVNULL,
        )  # fmt: skip

        def rows(name: str) -> list[dict]:
            # Synthea writes rows in thread order, so sort for a reproducible extract.
            with open(f"{tmp}/csv/{name}.csv", newline="", encoding="utf-8") as handle:
                return sorted(csv.DictReader(handle), key=lambda row: tuple(row.values()))

        patients = {row["Id"]: row for row in rows("patients")}
        providers = {row["Id"]: row["NAME"] for row in rows("providers")}
        encounters, conditions, medications, allergies = (
            rows(name) for name in ("encounters", "conditions", "medications", "allergies")
        )
    records = {}
    for pid, patient_id in SELECTED.items():
        person = patients[patient_id]
        wellness = [row for row in encounters
                    if row["PATIENT"] == patient_id and row["ENCOUNTERCLASS"] == "wellness"]  # fmt: skip
        # Lean on purpose: no SSN, licence, passport, address, coordinates, or costs.
        records[pid] = {
            "patient_id": patient_id,
            "name": f"{person['FIRST']} {person['LAST']}",
            "birthdate": person["BIRTHDATE"],
            "sex": person["GENDER"],
            "race": person["RACE"],
            "primary_care_provider": providers[max(wellness, key=lambda row: row["START"])["PROVIDER"]],
            "conditions": spans(conditions, patient_id),
            "medications": spans(medications, patient_id),
            "allergies": spans(allergies, patient_id, ("CATEGORY",)),
        }  # fmt: skip
    (FIXTURES / "synthea").mkdir(parents=True, exist_ok=True)
    (FIXTURES / "synthea/records.json").write_text(dump(records), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("build").add_argument("--out", type=Path, default=FIXTURES)
    commands.add_parser("synthea").add_argument("--jar", type=Path, required=True)
    args = parser.parse_args()
    build(args.out) if args.command == "build" else synthea(args.jar)
