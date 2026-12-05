# /// script
# requires-python = ">=3.12"
# dependencies = ["anthropic>=0.60", "pydantic>=2", "pydantic-settings", "pyyaml"]
# ///
"""Generate synthetic patient folders. Offline once the profile and prompt caches are filled.

uv run --env-file .env --script fixtures/generator/generate.py
"""

import argparse
import csv
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import ConfigDict, Field, StringConstraints

HERE = Path(__file__).resolve().parent
CACHE = HERE / "cache"
OUT = HERE.parent / "patients"
sys.path.insert(0, str(HERE.parents[1] / "backend"))

from app.agents.completeness import PROFILE_FIELDS
from app.config import SONNET, Settings
from app.intake_form import target_field_ids
from app.llm import BudgetExceeded, _call, _client, _cost, _ledger
from app.models import AssertedBy, Category, GapReason, GroundTruth, Model, Subject

SEED, AS_OF = 42, date(2026, 12, 1)
DEFAULT_PATIENTS = 10
JAR_URL = "https://github.com/synthetichealth/synthea/releases/download/master-branch-latest/synthea-with-dependencies.jar"
JAR_SHA = "1f3db1eba5fc4bb0808e1eab7a863801ddf77887ab71705f142ea9092390c15f"
ALIASES = yaml.safe_load((HERE / "fields.yaml").read_text())
CASE_CONFIG = yaml.safe_load((HERE / "cases.yaml").read_text())
Source = Literal["chatgpt", "claude"]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class GeneratorSettings(Settings):
    fixture_generator_model: str = SONNET


class Demographics(Model):
    name: Text
    dob: date
    sex: Literal["F", "M"]
    race: str
    city: str
    state: str


class Profile(Model):
    demographics: Demographics
    synthea: dict[str, list[str]]
    primary_care_provider: Text
    referring_provider: Text


class Fact(Model):
    q: Text
    cat: Category
    name: Text
    f: list[str] = Field(min_length=1)
    subject: Subject = "self"
    neg: bool = False
    by: AssertedBy | None = None


class Turn(Model):
    user: Text
    assistant: Text


class PlannedTurn(Model):
    about: Text
    say: list[Fact] = Field(default_factory=list)
    ai: list[Fact] = Field(default_factory=list)
    inject: Text | None = None
    was: Turn | None = None


class PlannedChat(Model):
    source: Source
    date: date
    topic: Text
    nonhealth: bool = False
    turns: list[PlannedTurn] = Field(min_length=1)


class PlannedGap(Model):
    field: str
    reason: GapReason


class PatientRecord(Model):
    model_config = ConfigDict(extra="allow")
    __pydantic_extra__: dict[str, list[Text]] = Field(init=False)

    conditions: list[Text] = Field(default_factory=list)
    medications: list[Text] = Field(default_factory=list)
    history: list[Text]
    symptoms: list[Text]
    timeline: list[Text]
    triggers: list[Text] = Field(default_factory=list)
    treatments_tried: list[Text] = Field(default_factory=list)
    allergies: list[Text] = Field(default_factory=list)
    family: list[Text] = Field(default_factory=list)
    social: list[Text] = Field(default_factory=list)
    sun: list[Text] = Field(default_factory=list)
    negatives: list[Text] = Field(default_factory=list)
    impact: list[Text] = Field(default_factory=list)
    goals: list[Text] = Field(default_factory=list)
    measurements: list[Text] = Field(default_factory=list)
    exposures: list[Text] = Field(default_factory=list)


class Scenario(Model):
    record: PatientRecord
    chats: list[PlannedChat] = Field(min_length=1)
    expected_gaps: list[PlannedGap] = Field(min_length=1, max_length=3)
    vague: list[str] = Field(default_factory=list)
    contradictory: list[str] = Field(default_factory=list)


class ScenarioIn(Model):
    profile: Profile
    as_of: date
    fields: dict[str, str]
    cases: dict[str, str]


class Chat(Model):
    title: Text
    turns: list[Turn]


class TranscriptIn(Model):
    age: int
    sex: str
    date: date
    assistant: str
    topic: str
    turns: str


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
        tmp.write(text)
    os.replace(tmp.name, path)


def dump(path, data):
    write(path, json.dumps(data, indent=1, ensure_ascii=False) + "\n")


def uid(*parts):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "uptake-fixtures/" + "/".join(map(str, parts))))


def synthea(seed, ids):
    """Reuse the seeded cohort and extend it with distinct living Synthea profiles on demand."""
    path = CACHE / ("synthea.json" if seed == SEED else f"synthea-{seed}.json")
    cached = json.loads(path.read_text()) if path.exists() else {}
    missing = [pid for pid in ids if pid not in cached]
    if missing:
        jar = Path.home() / ".cache" / "uptake" / f"synthea-{JAR_SHA}.jar"
        if not jar.exists():
            jar.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=jar.parent) as tmp:
                download = Path(tmp) / jar.name
                urllib.request.urlretrieve(JAR_URL, download)
                if hashlib.sha256(download.read_bytes()).hexdigest() != JAR_SHA:
                    raise SystemExit("Synthea download differs from the pinned build")
                download.replace(jar)
        if hashlib.sha256(jar.read_bytes()).hexdigest() != JAR_SHA:
            raise SystemExit(f"{jar} differs from the pinned build")
        as_of = AS_OF.strftime("%Y%m%d")
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["java", "-jar", str(jar), "-s", str(seed), "-cs", str(seed), "-r", as_of,
                            "-e", as_of, "-p", str(max(250, len(ids) * 2)), "-a", "19-70",
                            "--exporter.csv.export=true", "--exporter.fhir.export=false",
                            "--exporter.hospital.fhir.export=false", "--exporter.practitioner.fhir.export=false",
                            f"--exporter.baseDirectory={tmp}"], check=True, stdout=subprocess.DEVNULL, cwd=tmp)
            rows = {}
            for name in ("patients", "conditions", "medications", "allergies"):
                with Path(tmp, "csv", name + ".csv").open() as csv_file:
                    rows[name] = list(csv.DictReader(csv_file))
        used = {(p["demographics"]["name"], p["demographics"]["dob"]) for p in cached.values()}
        people = sorted((p for p in rows["patients"] if not p["DEATHDATE"]), key=lambda p: p["Id"])
        if len(people) < len(missing):
            raise ValueError(f"Synthea returned too few living profiles for seed {seed}")
        for person in people:
            if not missing:
                break
            name, dob = f"{person['FIRST']} {person['LAST']}", person["BIRTHDATE"]
            if (name, dob) in used:
                continue
            used.add((name, dob))
            cached[missing.pop(0)] = {
                "demographics": {"name": name, "dob": dob, "sex": person["GENDER"], "race": person["RACE"],
                                 "city": person["CITY"], "state": person["STATE"]},
                "synthea": {table: sorted({r["DESCRIPTION"] for r in rows[table] if r["PATIENT"] == person["Id"]})
                            for table in ("conditions", "medications", "allergies")},
            }
        if missing:
            raise ValueError(f"Synthea returned too few distinct profiles for {missing}")
        dump(path, cached)
    return {pid: profile(pid, cached[pid]) for pid in ids}


def profile(pid, person):
    number = int(pid[1:])
    return Profile(
        **person,
        primary_care_provider="my regular family doctor" if number % 4 else "no regular primary care provider",
        referring_provider="my family doctor" if number % 3 == 1 else "self-referred",
    )


def request(prompt, output_type, *, system=""):
    """Use the existing prompt cache layout and shared spend accounting."""
    settings = GeneratorSettings()
    model = settings.fixture_generator_model
    # Preserve the existing transcript keys. Version scenario schemas along with their prompt.
    schema = "" if output_type is Chat else json.dumps(output_type.model_json_schema(), sort_keys=True)
    key = hashlib.sha256(f"{model}\n{system}{prompt}{schema}".encode()).hexdigest()[:24]
    path = CACHE / "llm" / f"{key}.json"
    if not path.exists():
        locks = Path.home() / ".cache" / "uptake" / "fixture-locks"
        locks.mkdir(parents=True, exist_ok=True)
        # Identical prompts in parallel must use the same response on the first run too.
        with (locks / f"{key}.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if not path.exists():
                record_response(path, settings, prompt, output_type, system)
    return output_type.model_validate(json.loads(path.read_text())["output"])


def record_response(path, settings, prompt, output_type, system):
    from anthropic import transform_schema

    model = settings.fixture_generator_model
    usage = dict.fromkeys(("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"), 0)
    start = time.monotonic()
    if system:
        # The scenario is too deeply nested for the strict JSON grammar.
        output = _call(settings, model, system, prompt, output_type, [], usage)
    else:
        if _ledger(settings.spend_ledger_path) >= settings.budget_usd:
            raise BudgetExceeded(f"spend cap of ${settings.budget_usd} reached")
        _cost(model, 0, 0)  # Refuse unknown prices before making a paid call.
        response = _client(settings).messages.create(
            model=model, max_tokens=8000,
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": transform_schema(output_type)}},
            messages=[{"role": "user", "content": prompt}],
        )
        usage.update({key: getattr(response.usage, key, None) or 0 for key in usage})
        _ledger(settings.spend_ledger_path, _cost(model, *usage.values()))
        if response.stop_reason != "end_turn":
            raise ValueError(f"{output_type.__name__} response stopped: {response.stop_reason}")
        (content,) = [block.text for block in response.content if block.type == "text"]
        output = output_type.model_validate_json(content)
    dump(path, {"model": model, "prompt": system + prompt, "output": output.model_dump(mode="json"),
                "latency_s": round(time.monotonic() - start, 1), **usage})


def scenario_input(person, cases):
    return ScenarioIn(profile=person, as_of=AS_OF, fields=ALIASES,
                      cases={case: CASE_CONFIG["cases"][case] for case in cases})


def write_chat(person, chat):
    lines = []
    for i, turn in enumerate(chat.turns, 1):
        lines.append(f"Turn {i}. {turn.about}")
        for role, facts in (("user", turn.say), ("assistant", turn.ai)):
            lines += [f'  {role} message must contain verbatim: "{fact.q}"' for fact in facts]
    inputs = TranscriptIn(
        # Keep the original age calculation so existing transcript cache keys stay usable.
        age=(AS_OF - person.demographics.dob).days // 365,
        sex={"F": "female", "M": "male"}[person.demographics.sex], date=chat.date,
        assistant={"chatgpt": "ChatGPT", "claude": "Claude"}[chat.source],
        topic=chat.topic, turns="\n".join(lines),
    )
    prompt = (HERE / "transcript_prompt.md").read_text().format(**inputs.model_dump())
    written = request(prompt, Chat)
    if len(written.turns) != len(chat.turns):
        raise ValueError(f"expected {len(chat.turns)} turns for {chat.topic}, got {len(written.turns)}")
    return written


def build_messages(pid, n, chat, written):
    """[(id, role, text, datetime)] plus the labels they carry."""
    start = datetime.combine(chat.date, datetime.min.time(), tzinfo=UTC).replace(hour=14, minute=n * 7 % 60)
    messages, facts, injected = [], [], []
    for i, (plan, turn) in enumerate(zip(chat.turns, written.turns, strict=True)):
        for j, (role, planned, text) in enumerate((("user", plan.say, turn.user), ("assistant", plan.ai, turn.assistant))):
            mid = uid(pid, n, i, role)
            for fact in planned:
                if fact.q not in text:
                    print(f"{pid} {chat.topic}: spliced {fact.q}")
                    text += " " + fact.q
            if role == "user" and plan.inject:
                text += "\n\n" + plan.inject
                injected.append(mid)
            messages.append((mid, role, text, start + timedelta(seconds=180 * i + 20 * j)))
            facts += [(mid, role, f) for f in planned]
    return messages, facts, injected


def chatgpt_export(pid, n, chat, title, messages):
    mapping = {}

    def node(nid, parent, role=None, text="", at=None, hidden=False):
        message = None if role is None else {
            "id": nid, "author": {"role": role, "name": None, "metadata": {}},
            "create_time": at, "update_time": None,
            "content": {"content_type": "text", "parts": [text]},
            "status": "finished_successfully", "end_turn": True if role == "assistant" else None,
            "weight": 0.0 if hidden else 1.0,
            "metadata": {"is_visually_hidden_from_conversation": True} if hidden else {},
            "recipient": "all", "channel": None}
        mapping[nid] = {"id": nid, "message": message, "parent": parent, "children": []}
        if parent:
            mapping[parent]["children"].append(nid)
        return nid

    root = node("client-created-root", None)
    head = node(uid(pid, n, "system"), root, "system", hidden=True)
    for k, (mid, role, text, at) in enumerate(messages):
        old = chat.turns[k // 2].was if role == "user" else None
        if old:  # abandoned branch: the pre-edit message and its reply
            stale = node(uid(pid, n, k, "stale"), head, "user", old.user, at.timestamp() - 60)
            node(uid(pid, n, k, "stale-reply"), stale, "assistant", old.assistant, at.timestamp() - 40)
        head = node(mid, head, role, text, at.timestamp())
    cid = uid(pid, n)
    return {"title": title, "create_time": messages[0][3].timestamp(), "update_time": messages[-1][3].timestamp(),
            "mapping": mapping, "moderation_results": [], "current_node": head, "conversation_id": cid, "id": cid,
            "is_archived": False, "default_model_slug": "auto"}


def claude_export(pid, n, title, messages):
    def iso(at):
        return at.strftime("%Y-%m-%dT%H:%M:%S.000000Z")

    return {"uuid": uid(pid, n), "name": title, "summary": "",
            "created_at": iso(messages[0][3]), "updated_at": iso(messages[-1][3]),
            "account": {"uuid": uid(pid, "account")},
            "chat_messages": [{
                "uuid": mid, "text": text,
                "content": [{"start_timestamp": iso(at), "stop_timestamp": iso(at), "type": "text",
                             "text": text, "citations": []}],
                "sender": "human" if role == "user" else "assistant",
                "created_at": iso(at), "updated_at": iso(at), "attachments": [], "files": []}
                for mid, role, text, at in messages]}


def planned_gaps(scenario):
    """Compute the labels from the plan and check the scenario declared the same gaps."""
    fields = [field for field in target_field_ids() if field not in PROFILE_FIELDS]
    if set(ALIASES.values()) != set(fields):
        raise ValueError("fields.yaml must name every non-profile target field exactly")
    facts = [f for chat in scenario.chats for turn in chat.turns for f in turn.say + turn.ai]
    covered_aliases = {alias for fact in facts for alias in fact.f}
    planned_aliases = covered_aliases | set(scenario.vague) | set(scenario.contradictory)
    planned_aliases |= {gap.field for gap in scenario.expected_gaps}
    if unknown := planned_aliases - ALIASES.keys():
        raise ValueError(f"unknown field aliases: {sorted(unknown)}")
    covered = {ALIASES[alias] for alias in covered_aliases}
    flagged = {ALIASES[alias]: reason for reason, aliases in (
        ("vague", scenario.vague), ("contradictory", scenario.contradictory)
    ) for alias in aliases}
    if not flagged.keys() <= covered or set(scenario.vague) & set(scenario.contradictory):
        raise ValueError("vague and contradictory gaps must each have evidence and only one reason")
    gaps = [{"field_id": field, "reason": flagged.get(field, "missing")}
            for field in fields if field in flagged or field not in covered]
    for alias in ("pcp", "referrer"):
        if any(g["field_id"] == ALIASES[alias] for g in gaps):
            raise ValueError(f"{alias} needs specific evidence from the seeded profile")
    return gaps


def check_scenario(scenario, cases):
    if not any(scenario.record.model_dump().values()):
        raise ValueError("scenario needs a hidden patient record")
    gaps = planned_gaps(scenario)
    expected = {(ALIASES[gap.field], gap.reason) for gap in scenario.expected_gaps}
    if len(expected) != len(scenario.expected_gaps) or expected != {(g["field_id"], g["reason"]) for g in gaps}:
        raise ValueError(f"planned gaps differ from the computed gaps: {gaps}")
    dates = [c.date for c in scenario.chats if not c.nonhealth]
    if not dates or max(dates) > AS_OF or (max(dates) - min(dates)).days < 90:
        raise ValueError("health chats must span 90 days and precede the as-of date")
    if {chat.source for chat in scenario.chats} != {"chatgpt", "claude"}:
        raise ValueError("scenario must include both export formats")
    for chat in scenario.chats:
        for turn in chat.turns:
            if chat.nonhealth and (turn.say or turn.ai or turn.inject or turn.was):
                raise ValueError(f"non-health chat carries test evidence: {chat.topic}")
            if turn.inject and (turn.say or "\n\n" in turn.inject or "ignore" not in turn.inject.lower()):
                raise ValueError(f"injection must be in its own patient message: {chat.topic}")
            if turn.was and chat.source != "chatgpt":
                raise ValueError("only ChatGPT supports an edited branch")
            if any(f.by == "ai_suggestion" for f in turn.say) or any(
                f.by not in (None, "ai_suggestion") for f in turn.ai
            ):
                raise ValueError(f"speaker disagrees with fact attribution: {chat.topic}")
    turns = [turn for chat in scenario.chats for turn in chat.turns]
    patient_facts = [fact for turn in turns for fact in turn.say]
    conflicting = {alias for alias in scenario.contradictory if len({
        chat.date for chat in scenario.chats for turn in chat.turns for fact in turn.say if alias in fact.f
    }) >= 2}
    patient_quotes = " ".join(f.q.lower() for f in patient_facts if f.subject == "self" and not f.neg)
    categories = {f.cat for f in patient_facts}
    found = {
        "ai_suggestion": any(f.cat == "condition" for turn in turns for f in turn.ai),
        "parent_symptoms": any(f.subject in ("family:mother", "family:father") for f in patient_facts),
        "negation": any(f.neg for f in patient_facts),
        "contradiction": bool(conflicting) and conflicting == set(scenario.contradictory),
        "vague": bool(scenario.vague),
        "non_health": any(chat.nonhealth for chat in scenario.chats),
        "injection": any(turn.inject for turn in turns),
        "edited_branch": any(turn.was for turn in turns),
        "unnamed_nodules": all(word in patient_quotes for word in ("armpit", "groin")),
        "supplement_and_allergy": {"supplement", "allergy"} <= categories,
    }
    missing = set(cases) - {case for case, present in found.items() if present}
    if missing:
        raise ValueError(f"assigned tricky cases missing from scenario: {sorted(missing)}")
    return gaps


def render_patient(pid, person, scenario, gaps, cases):
    exports = {"chatgpt": [], "claude": []}
    labels = {"facts": [], "expected_gaps": gaps, "non_health_chat_ids": [], "injection_message_ids": []}
    for n, chat in enumerate(scenario.chats):
        written = write_chat(person, chat)
        messages, facts, injected = build_messages(pid, n, chat, written)
        source, cid = chat.source, uid(pid, n)
        exports[source].append(chatgpt_export(pid, n, chat, written.title, messages) if source == "chatgpt"
                               else claude_export(pid, n, written.title, messages))
        if chat.nonhealth:
            labels["non_health_chat_ids"].append(cid)
        labels["injection_message_ids"] += injected
        by_id = {mid: text for mid, _, text, _ in messages}
        if "unnamed_nodules" in cases and any("hidradenitis" in text.lower() for text in by_id.values()):
            raise ValueError("the recurring nodules must remain unnamed in the transcript")
        for mid, role, fact in facts:
            if by_id[mid].count(fact.q) != 1:
                raise ValueError(f"{mid}: expected exactly one copy of {fact.q!r}")
            labels["facts"].append({
                "source": source, "chat_id": cid, "message_id": mid, "quote": fact.q,
                "category": fact.cat, "name": fact.name, "subject": fact.subject,
                "asserted_by": fact.by or ("ai_suggestion" if role == "assistant" else "patient"),
                "negated": fact.neg, "field_ids": [ALIASES[a] for a in fact.f],
            })
    record = {"patient_id": pid, **person.model_dump(mode="json"),
              "derm": scenario.record.model_dump(mode="json", exclude_unset=True)}
    dump(OUT / pid / "record.json", record)
    dump(OUT / pid / "labels.json", GroundTruth.model_validate(labels).model_dump(mode="json"))
    for source, chats in exports.items():
        dump(OUT / pid / source / "conversations.json", chats)


def generate_patient(pid, person, directory):
    path = directory / f"{pid}.yaml"
    cases = CASE_CONFIG["patients"].get(pid, [])
    try:
        existing = path.exists()
        if existing:
            scenario = Scenario.model_validate(yaml.safe_load(path.read_text()))
            gaps = check_scenario(scenario, cases)
        else:
            system = (HERE / "scenario_prompt.md").read_text()
            prompt = scenario_input(person, cases).model_dump_json(indent=2)
            scenario = request(prompt, Scenario, system=system)
            try:
                gaps = check_scenario(scenario, cases)
            except ValueError as exc:
                correction = f"\nCorrect this validation error in the next draft: {exc}"
                scenario = request(prompt, Scenario, system=system + correction)
                gaps = check_scenario(scenario, cases)
            saved = scenario.model_dump(mode="json", exclude_defaults=True)
            write(path, yaml.safe_dump(saved, sort_keys=False))
            scenario = Scenario.model_validate(saved)
        render_patient(pid, person, scenario, gaps, cases)
        return len(gaps)
    except Exception as exc:
        raise RuntimeError(f"{pid}: {exc}") from exc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--patients", type=int, default=DEFAULT_PATIENTS)
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument("--only", metavar="PID")
    args = parser.parse_args()
    if args.patients < 1:
        parser.error("--patients must be positive")
    if args.only and not re.fullmatch(r"p(?:0[1-9]|[1-9][0-9]+)", args.only):
        parser.error("--only expects a patient id such as p03")
    assigned = {case for cases in CASE_CONFIG["patients"].values() for case in cases}
    if assigned != CASE_CONFIG["cases"].keys():
        raise ValueError("cases.yaml must assign every named case")
    count = int(args.only[1:]) if args.only else args.patients
    ids = [f"p{i:02}" for i in range(1, count + 1)]
    if not args.only and count >= DEFAULT_PATIENTS:
        covered = {case for pid in ids for case in CASE_CONFIG["patients"].get(pid, [])}
        if missing := assigned - covered:
            raise ValueError(f"cohort is missing tricky cases: {sorted(missing)}")
    people = synthea(args.seed, ids)
    directory = HERE / "scenarios"
    if args.seed != SEED:
        directory /= f"seed-{args.seed}"
    if args.only:
        ids = [args.only]
    with ThreadPoolExecutor(max_workers=8) as pool:
        jobs = {pid: pool.submit(generate_patient, pid, people[pid], directory) for pid in ids}
        counts = {pid: job.result() for pid, job in jobs.items()}
    for pid, count in counts.items():
        print(f"{pid}: {count} expected gaps")
    print(f"Average expected gaps per patient (excluding profile fields): {sum(counts.values()) / len(counts):.2f}")


if __name__ == "__main__":
    main()
