"""All data access goes through Repo. Rows are pydantic models with a str `id`."""

from contextlib import contextmanager
from copy import deepcopy
from typing import Any, ContextManager, Protocol, TypeVar

from pydantic import BaseModel
from pydantic_core import to_jsonable_python

TABLES = frozenset(
    "patients sessions source_messages facts fact_evidence gaps questions answers outputs "
    "agent_runs audit_log".split()
)

T = TypeVar("T", bound=BaseModel)


class Repo(Protocol):
    def add(self, table: str, row: BaseModel) -> None: ...
    def get(self, table: str, id: str, type: type[T]) -> T | None: ...
    def query(self, table: str, type: type[T], **equals: Any) -> list[T]: ...
    def update(self, table: str, id: str, **fields: Any) -> None: ...
    def worker(self) -> ContextManager["Repo"]: ...


def _check(table: str) -> None:
    if table not in TABLES:
        raise ValueError(f"unknown table {table!r}")


def _check_update(table: str, fields: dict) -> None:
    _check(table)
    if table == "facts" and set(fields) != {"superseded_by"}:
        raise ValueError("facts are append-only: only superseded_by can be updated")


class InMemoryRepo:
    def __init__(self) -> None:
        self._tables: dict[str, dict[str, dict]] = {t: {} for t in TABLES}

    def add(self, table, row):
        _check(table)
        data = row.model_dump(mode="json")
        if data["id"] in self._tables[table]:
            raise ValueError(f"duplicate id {data['id']!r} in {table}")
        self._tables[table][data["id"]] = data

    def get(self, table, id, type):
        _check(table)
        data = self._tables[table].get(id)
        return None if data is None else type.model_validate(deepcopy(data))

    def query(self, table, type, **equals):
        _check(table)
        want = to_jsonable_python(equals)
        return [
            type.model_validate(deepcopy(d))
            for d in self._tables[table].copy().values()
            if all(d.get(k) == v for k, v in want.items())
        ]

    def update(self, table, id, **fields):
        _check_update(table, fields)
        self._tables[table][id] = self._tables[table][id] | to_jsonable_python(fields)

    @contextmanager
    def worker(self):
        yield self


class SupabaseRepo:
    """Postgres via psycopg; a lazy connection for each request or background job.

    Autocommit: every operation commits on its own, as with a connection per operation, so work
    done before a failure stays saved. A new connection costs ~120 ms against ~13 ms per reuse.
    """

    def __init__(self, settings) -> None:
        self._settings = settings
        self._url = settings.supabase_db_url
        self._schema = settings.db_schema
        self._conn = None

    def _run(self, query: str, table: str, params: list) -> list:
        import psycopg
        from psycopg import sql

        _check(table)
        statement = sql.SQL(query).format(table=sql.Identifier(self._schema, table))
        if self._conn is None or self._conn.closed:
            # prepare_threshold=None: Supabase's transaction pooler rejects prepared statements.
            self._conn = psycopg.connect(self._url, prepare_threshold=None, autocommit=True)
        cursor = self._conn.execute(statement, params)
        return cursor.fetchall() if cursor.description else []

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()

    @contextmanager
    def worker(self):
        repo = SupabaseRepo(self._settings)
        try:
            yield repo
        finally:
            repo.close()

    def add(self, table, row):
        from psycopg.types.json import Jsonb

        data = row.model_dump(mode="json")
        self._run(
            "insert into {table} (id, session_id, data) values (%s, %s, %s)",
            table,
            [data["id"], data.get("session_id"), Jsonb(data)],
        )

    def get(self, table, id, type):
        rows = self._run("select data from {table} where id = %s", table, [id])
        return type.model_validate(rows[0][0]) if rows else None

    def query(self, table, type, **equals):
        from psycopg.types.json import Jsonb

        where, params = ["true"], []
        for key, value in to_jsonable_python(equals).items():
            where.append("data -> %s::text = %s")
            params += [key, Jsonb(value)]
        rows = self._run(
            "select data from {table} where " + " and ".join(where) + " order by created_at, id",
            table,
            params,
        )
        return [type.model_validate(r[0]) for r in rows]

    def update(self, table, id, **fields):
        from psycopg.types.json import Jsonb

        _check_update(table, fields)
        patch = Jsonb(to_jsonable_python(fields))
        rows = self._run(
            "update {table} set data = data || %s, "
            "session_id = coalesce((data || %s) ->> 'session_id', session_id) "
            "where id = %s returning id",
            table,
            [patch, patch, id],
        )
        if not rows:
            raise KeyError(id)
