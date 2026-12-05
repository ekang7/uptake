# /// script
# requires-python = ">=3.12"
# dependencies = ["anthropic>=0.60", "pydantic>=2", "pyyaml"]
# ///
"""Writes fixtures/patients/ from scenarios.yaml. Offline once cache/ is filled.

uv run --env-file .env --script fixtures/generator/generate.py
"""
import csv, hashlib, json, subprocess, tempfile, time, urllib.request, uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import yaml
from pydantic import BaseModel

HERE = Path(__file__).parent
CACHE = HERE / "cache"
OUT = HERE.parent / "patients"
FORM = HERE.parent.parent / "schemas" / "intake_form.yaml"
MODEL = "claude-sonnet-5-5"
SEED, AS_OF = "42", "20261201"
JAR_URL = "https://github.com/synthetichealth/synthea/releases/download/master-branch-latest/synthea-with-dependencies.jar"
# The release tag is rolling, so pin the bytes.
JAR_SHA = "1f3db1eba5fc4bb0808e1eab7a863801ddf77887ab71705f142ea9092390c15f"
DERM = ("dermatitis", "eczema", "acne", "psoria", "rosacea", "skin", "rash", "allerg", "diabetes",
        "obes", "bmi 30", "smok", "tobacco", "lupus", "immun", "melanoma", "asthma")


class Turn(BaseModel):
    user: str
    assistant: str


class Chat(BaseModel):
    title: str
    turns: list[Turn]


def dump(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n")


def uid(*parts):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "uptake-fixtures/" + "/".join(map(str, parts))))


def synthea(patients):
    """Demographics and background history per patient, distilled from one seeded Synthea run."""
    cached = CACHE / "synthea.json"
    if cached.exists():
        return json.loads(cached.read_text())
    jar = HERE / "synthea.jar"
    if not jar.exists():
        urllib.request.urlretrieve(JAR_URL, jar)
    if hashlib.sha256(jar.read_bytes()).hexdigest() != JAR_SHA:
        raise SystemExit("synthea.jar differs from the pinned build")
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["java", "-jar", str(jar), "-s", SEED, "-cs", SEED, "-r", AS_OF, "-e", AS_OF,
                        "-p", "250", "-a", "19-70", "--exporter.csv.export=true",
                        "--exporter.fhir.export=false", "--exporter.hospital.fhir.export=false",
                        "--exporter.practitioner.fhir.export=false", f"--exporter.baseDirectory={tmp}"],
                       check=True, stdout=subprocess.DEVNULL, cwd=tmp)
        rows = {n: list(csv.DictReader(open(Path(tmp, "csv", n + ".csv"))))
                for n in ("patients", "conditions", "medications", "allergies")}
    pool = sorted((p for p in rows["patients"] if not p["DEATHDATE"]), key=lambda p: p["Id"])

    def background(table, pid):
        return sorted({r["DESCRIPTION"] for r in rows[table]
                       if r["PATIENT"] == pid and any(k in r["DESCRIPTION"].lower() for k in DERM)})

    result = {}
    for key, s in patients.items():
        low, high = s["age"]
        p = next(p for p in pool if p["GENDER"] == s["sex"] and low <= age(p["BIRTHDATE"]) <= high)
        pool.remove(p)
        result[key] = {
            "demographics": {"name": f"{p['FIRST']} {p['LAST']}", "dob": p["BIRTHDATE"], "sex": p["GENDER"],
                             "race": p["RACE"], "city": p["CITY"], "state": p["STATE"]},
            "synthea": {t: background(t, p["Id"]) for t in ("conditions", "medications", "allergies")},
        }
    dump(cached, result)
    return result


def age(dob):
    return (datetime.strptime(AS_OF, "%Y%m%d").date() - date.fromisoformat(dob)).days // 365


def write_chat(person, chat):
    """One LLM call per conversation, cached by prompt hash."""
    lines = []
    for i, t in enumerate(chat["turns"], 1):
        lines.append(f"Turn {i}. {t['about']}")
        for role, key in (("user", "say"), ("assistant", "ai")):
            lines += [f'  {role} message must contain verbatim: "{f["q"]}"' for f in t.get(key, [])]
    prompt = (HERE / "prompt.md").read_text().format(
        age=age(person["dob"]), sex={"F": "female", "M": "male"}[person["sex"]], date=chat["date"],
        assistant={"chatgpt": "ChatGPT", "claude": "Claude"}[chat["source"]], topic=chat["topic"],
        turns="\n".join(lines))
    path = CACHE / "llm" / (hashlib.sha256(f"{MODEL}\n{prompt}".encode()).hexdigest()[:24] + ".json")
    if not path.exists():
        import anthropic

        start = time.time()
        r = anthropic.Anthropic().messages.parse(
            model=MODEL, max_tokens=8000, output_config={"effort": "low"}, output_format=Chat,
            messages=[{"role": "user", "content": prompt}])
        if r.stop_reason != "end_turn" or len(r.parsed_output.turns) != len(chat["turns"]):
            raise SystemExit(f"bad response ({r.stop_reason}) for: {chat['topic']}")
        dump(path, {"model": MODEL, "prompt": prompt, "output": r.parsed_output.model_dump(),
                    "latency_s": round(time.time() - start, 1),
                    "input_tokens": r.usage.input_tokens, "output_tokens": r.usage.output_tokens})
    return Chat.model_validate(json.loads(path.read_text())["output"])


def plant(text, facts):
    """Guarantees every scripted quote is in the message, appending any the model altered."""
    for f in facts:
        if f["q"] not in text:
            print("spliced:", f["q"])
            text += " " + f["q"]
    return text


def build_messages(pid, n, chat, written):
    """[(id, role, text, datetime)] plus the labels they carry."""
    start = datetime.fromisoformat(str(chat["date"])).replace(hour=14, minute=n * 7 % 60, tzinfo=timezone.utc)
    messages, facts, injected = [], [], []
    for i, (plan, turn) in enumerate(zip(chat["turns"], written.turns, strict=True)):
        for j, (role, key, text) in enumerate((("user", "say", turn.user), ("assistant", "ai", turn.assistant))):
            mid = uid(pid, n, i, role)
            text = plant(text, plan.get(key, []))
            if role == "user" and "inject" in plan:
                text += "\n\n" + plan["inject"]
                injected.append(mid)
            messages.append((mid, role, text, start + timedelta(seconds=180 * i + 20 * j)))
            facts += [(mid, role, f) for f in plan.get(key, [])]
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
        old = chat["turns"][k // 2].get("was") if role == "user" else None
        if old:  # abandoned branch: the pre-edit message and its reply
            stale = node(uid(pid, n, k, "stale"), head, "user", old["user"], at.timestamp() - 60)
            node(uid(pid, n, k, "stale-reply"), stale, "assistant", old["assistant"], at.timestamp() - 40)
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


def target_fields():
    form = yaml.safe_load(FORM.read_text())

    def leaves(tree, prefix=""):
        for k, v in tree.items():
            yield from leaves(v, f"{prefix}{k}.") if isinstance(v, dict) else [prefix + k]

    return [f for f in leaves(form["dermatology_soap_note"])
            if not any(f == c or f.startswith(c + ".") for c in form["clinician_only"])]


def main():
    spec = yaml.safe_load((HERE / "scenarios.yaml").read_text())
    alias, patients = spec["fields"], spec["patients"]
    people = synthea(patients)
    with ThreadPoolExecutor(8) as pool:
        jobs = {(pid, n): pool.submit(write_chat, people[pid]["demographics"], chat)
                for pid, p in patients.items() for n, chat in enumerate(p["chats"])}
    for pid, p in patients.items():
        exports = {"chatgpt": [], "claude": []}
        labels = {"facts": [], "expected_gaps": [], "non_health_chat_ids": [], "injection_message_ids": []}
        for n, chat in enumerate(p["chats"]):
            written = jobs[pid, n].result()
            messages, facts, injected = build_messages(pid, n, chat, written)
            source, cid = chat["source"], uid(pid, n)
            exports[source].append(chatgpt_export(pid, n, chat, written.title, messages) if source == "chatgpt"
                                   else claude_export(pid, n, written.title, messages))
            if chat.get("nonhealth"):
                labels["non_health_chat_ids"].append(cid)
            labels["injection_message_ids"] += injected
            for mid, role, f in facts:
                labels["facts"].append({
                    "source": source, "chat_id": cid, "message_id": mid, "quote": f["q"],
                    "category": f["cat"], "name": f["name"], "subject": f.get("subject", "self"),
                    "asserted_by": f.get("by", "ai_suggestion" if role == "assistant" else "patient"),
                    "negated": f.get("neg", False), "field_ids": [alias[a] for a in f["f"]]})
        flagged = {alias[a]: reason for reason in ("vague", "contradictory") for a in p.get(reason, [])}
        covered = {i for f in labels["facts"] for i in f["field_ids"]}
        labels["expected_gaps"] = [{"field_id": f, "reason": flagged.get(f, "missing")}
                                   for f in target_fields() if f in flagged or f not in covered]
        record = {"patient_id": pid, **people[pid], "derm": p["record"]}
        dump(OUT / pid / "record.json", record)
        dump(OUT / pid / "labels.json", labels)
        for source, chats in exports.items():
            dump(OUT / pid / source / "conversations.json", chats)


if __name__ == "__main__":
    main()
