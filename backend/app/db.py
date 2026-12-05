"""Explicit schema commands and session-scoped persistence."""

import argparse
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from threading import Lock

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.types.json import Jsonb

from .config import Settings
from .models import ClinicalFact, SessionState, SourceMessage

SCHEMA = "uptake_codex"
TABLES = {
    "patients", "sessions", "source_messages", "facts", "fact_evidence",
    "gaps", "questions", "answers", "outputs", "agent_runs",
}


def connect(settings: Settings | None = None) -> psycopg.Connection:
    settings = settings if settings is not None else Settings()
    if settings.supabase_db_url is None:
        raise ValueError("Configure SUPABASE_DB_URL")
    options = conninfo_to_dict(settings.supabase_db_url.get_secret_value())
    if options.get("sslmode") not in {"require", "verify-ca", "verify-full"}:
        options["sslmode"] = "require"
    try:
        timeout = int(options.get("connect_timeout", "0"))
    except ValueError:
        raise ValueError("SUPABASE_DB_URL has an invalid connect_timeout") from None
    if timeout <= 0:
        options["connect_timeout"] = "5"
    return psycopg.connect(**options)


def apply_schema() -> None:
    with connect() as connection:
        connection.execute("SELECT pg_advisory_xact_lock(2091753921)")
        connection.execute(Path(__file__).with_name("schema.sql").read_text(encoding="utf-8"))


def check_schema() -> None:
    with connect() as connection:
        connection.execute("SET TRANSACTION READ ONLY")
        rows = connection.execute(
            """
            SELECT c.relname, EXISTS (
                SELECT 1
                FROM pg_roles AS r
                WHERE r.rolname IN ('anon', 'authenticated', 'service_role')
                    AND (has_schema_privilege(r.oid, n.oid, 'USAGE')
                        OR has_table_privilege(r.oid, c.oid, 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER'))
            )
            FROM pg_class AS c JOIN pg_namespace AS n ON n.oid = c.relnamespace
            WHERE n.nspname = %s AND c.relkind = 'r'
            """,
            (SCHEMA,),
        ).fetchall()
        missing = TABLES.difference(name for name, _ in rows)
        exposed = TABLES.intersection(name for name, public in rows if public)
        if missing or exposed:
            raise ValueError(f"Schema check failed. Missing tables: {sorted(missing)}. Exposed tables: {sorted(exposed)}.")


def _check_evidence(fact: ClinicalFact, messages: dict[str, SourceMessage]) -> None:
    for evidence in fact.evidence:
        message = messages.get(evidence.message_id)
        if message is None or message.chat_id != evidence.chat_id or evidence.quote not in message.text:
            raise ValueError("Fact evidence does not match a source message in the session")


class Database:
    def __init__(self, settings: Settings | None = None):
        self.settings = settings

    def create_session(self, patient_id: str, session_id: str, *, review: list[dict] | None = None) -> None:
        with connect(self.settings) as conn:
            conn.execute(
                "INSERT INTO uptake_codex.patients (id) VALUES (%s) ON CONFLICT DO NOTHING",
                (patient_id,),
            )
            conn.execute(
                "INSERT INTO uptake_codex.sessions (id, patient_id, state) VALUES (%s, %s, %s)",
                (session_id, patient_id, SessionState.INGESTED),
            )

            if review is not None:
                conn.execute(
                    "INSERT INTO uptake_codex.outputs (session_id, kind, data) VALUES (%s, 'review', %s)",
                    (session_id, Jsonb(review)),
                )

    def intake_data(self, patient_id: str, session_id: str, kind: str) -> list[dict] | dict | None:
        with connect(self.settings) as conn:
            row = conn.execute(
                """
                SELECT data FROM uptake_codex.outputs JOIN uptake_codex.sessions
                    ON session_id = sessions.id
                WHERE session_id = %s AND patient_id = %s AND kind = %s
                """,
                (session_id, patient_id, kind),
            ).fetchone()
            return row[0] if row else None

    def update_intake(
        self, patient_id: str, session_id: str, transition: Callable[[dict | None], tuple[SessionState, dict] | None],
    ) -> dict | None:
        # The session lock covers both the round check and the write.
        with connect(self.settings) as conn:
            owner = conn.execute(
                "SELECT id FROM uptake_codex.sessions WHERE id = %s AND patient_id = %s FOR UPDATE",
                (session_id, patient_id),
            ).fetchone()
            if owner is None:
                return None
            existing = conn.execute(
                "SELECT data FROM uptake_codex.outputs WHERE session_id = %s AND kind = 'intake'",
                (session_id,),
            ).fetchone()
            current = existing[0] if existing else None
            updated = transition(current)
            if updated is None:
                return current
            state, data = updated
            conn.execute(
                """
                INSERT INTO uptake_codex.outputs (session_id, kind, data) VALUES (%s, 'intake', %s)
                ON CONFLICT (session_id, kind) DO UPDATE SET data = EXCLUDED.data
                """,
                (session_id, Jsonb(data)),
            )
            conn.execute("UPDATE uptake_codex.sessions SET state = %s WHERE id = %s", (state, session_id))
            return data

    def add_message(self, session_id: str, message: SourceMessage) -> None:
        with connect(self.settings) as conn:
            conn.execute(
                "INSERT INTO uptake_codex.source_messages (session_id, id, chat_id, data) VALUES (%s, %s, %s, %s)",
                (session_id, message.id, message.chat_id, Jsonb(message.model_dump(mode="json"))),
            )

    def add_fact(
        self, session_id: str, fact: ClinicalFact, *, supersedes: str | None = None
    ) -> None:
        with connect(self.settings) as conn:
            messages = {
                message_id: SourceMessage.model_validate(data)
                for message_id, data in conn.execute(
                    "SELECT id, data FROM uptake_codex.source_messages WHERE session_id = %s AND id = ANY(%s)",
                    (session_id, [item.message_id for item in fact.evidence]),
                )
            }
            _check_evidence(fact, messages)
            conn.execute(
                "INSERT INTO uptake_codex.facts (session_id, id, data) VALUES (%s, %s, %s)",
                (session_id, fact.id, Jsonb(fact.model_dump(mode="json"))),
            )
            with conn.cursor() as cursor:
                cursor.executemany(
                    """
                    INSERT INTO uptake_codex.fact_evidence
                        (session_id, fact_id, position, message_id, chat_id, quote)
                        VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    [
                        (session_id, fact.id, position, item.message_id, item.chat_id, item.quote)
                        for position, item in enumerate(fact.evidence)
                    ],
                )
            if supersedes is not None:
                updated = conn.execute(
                    """
                    UPDATE uptake_codex.facts SET superseded_by = %s
                    WHERE session_id = %s AND id = %s AND id <> %s AND superseded_by IS NULL
                    """,
                    (fact.id, session_id, supersedes, fact.id),
                )
                if updated.rowcount != 1:
                    raise ValueError("Cannot supersede a missing or inactive fact")

    def facts(self, session_id: str, *, include_history: bool = False) -> list[ClinicalFact]:
        with connect(self.settings) as conn:
            return [
                ClinicalFact.model_validate(data)
                for (data,) in conn.execute(
                    """
                    SELECT data FROM uptake_codex.facts
                    WHERE session_id = %s AND (%s OR superseded_by IS NULL) ORDER BY id COLLATE "C"
                    """,
                    (session_id, include_history),
                )
            ]


class MemoryDatabase:
    def __init__(self):
        self._messages: dict[str, dict[str, SourceMessage]] = {}
        self._facts: dict[str, dict[str, tuple[ClinicalFact, str | None]]] = {}
        self._lock = Lock()
        self._intakes: dict[str, tuple[str, dict]] = {}

    def create_session(self, patient_id: str, session_id: str, *, review: list[dict] | None = None) -> None:
        with self._lock:
            if session_id in self._messages:
                raise ValueError("Session already exists")
            self._messages[session_id] = {}
            self._facts[session_id] = {}

            if review is not None:
                self._intakes[session_id] = (patient_id, {"review": deepcopy(review)})

    def intake_data(self, patient_id: str, session_id: str, kind: str) -> list[dict] | dict | None:
        with self._lock:
            owner, data = self._intakes.get(session_id, (None, {}))
            return deepcopy(data.get(kind)) if patient_id == owner else None

    def update_intake(
        self, patient_id: str, session_id: str, transition: Callable[[dict | None], tuple[SessionState, dict] | None],
    ) -> dict | None:
        with self._lock:
            owner, data = self._intakes.get(session_id, (None, {}))
            if patient_id != owner:
                return None
            updated = transition(deepcopy(data.get("intake")))
            if updated is not None:
                _, data["intake"] = updated
            return deepcopy(data.get("intake"))

    def add_message(self, session_id: str, message: SourceMessage) -> None:
        with self._lock:
            messages = self._messages[session_id]
            if message.id in messages:
                raise ValueError("Message already exists")
            messages[message.id] = message.model_copy(deep=True)

    def add_fact(
        self, session_id: str, fact: ClinicalFact, *, supersedes: str | None = None
    ) -> None:
        with self._lock:
            _check_evidence(fact, self._messages[session_id])
            facts = self._facts[session_id]
            if fact.id in facts:
                raise ValueError("Fact already exists")
            if supersedes is not None:
                if supersedes not in facts or facts[supersedes][1] is not None:
                    raise ValueError("Cannot supersede a missing or inactive fact")
                facts[supersedes] = (facts[supersedes][0], fact.id)
            facts[fact.id] = (fact.model_copy(deep=True), None)

    def facts(self, session_id: str, *, include_history: bool = False) -> list[ClinicalFact]:
        with self._lock:
            return [
                fact.model_copy(deep=True)
                for fact, replacement in sorted(self._facts.get(session_id, {}).values(), key=lambda entry: entry[0].id)
                if include_history or replacement is None
            ]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["apply", "check"])
    args = parser.parse_args()
    try:
        if args.command == "apply":
            apply_schema()
        else:
            check_schema()
    except psycopg.Error as error:
        parser.exit(1, f"Database {args.command} failed ({type(error).__name__}, SQLSTATE {error.sqlstate}).\n")
    except ValueError as error:
        parser.exit(1, f"{error}\n")
    print(f"Database {args.command} succeeded for {SCHEMA}.")


if __name__ == "__main__":
    main()
