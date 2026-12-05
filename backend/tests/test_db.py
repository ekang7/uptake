from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from app.db import TABLES, InMemoryRepo


class Row(BaseModel):
    id: str
    session_id: str = "s1"
    name: str = ""
    superseded_by: str | None = None


def test_add_get_query_update():
    repo = InMemoryRepo()
    repo.add("gaps", Row(id="a", name="x"))
    repo.add("gaps", Row(id="b", session_id="s2"))
    assert repo.get("gaps", "a", Row).name == "x"
    assert repo.get("gaps", "zz", Row) is None
    assert [r.id for r in repo.query("gaps", Row, session_id="s2")] == ["b"]
    repo.update("gaps", "a", name="y")
    assert repo.get("gaps", "a", Row).name == "y"
    with pytest.raises(ValueError, match="duplicate"):
        repo.add("gaps", Row(id="a"))
    with pytest.raises(ValueError, match="unknown table"):
        repo.add("nope", Row(id="a"))


def test_returned_rows_do_not_alias_storage():
    class Nested(BaseModel):
        id: str
        data: dict[str, Any]

    repo = InMemoryRepo()
    repo.add("facts", Nested(id="f1", data={"a": {"b": 1}}))
    repo.get("facts", "f1", Nested).data["a"]["b"] = 2
    repo.query("facts", Nested)[0].data["a"]["b"] = 3
    assert repo.get("facts", "f1", Nested).data == {"a": {"b": 1}}


def test_facts_are_append_only():
    repo = InMemoryRepo()
    repo.add("facts", Row(id="f1"))
    with pytest.raises(ValueError, match="append-only"):
        repo.update("facts", "f1", name="changed")
    repo.update("facts", "f1", superseded_by="f2")
    assert repo.get("facts", "f1", Row).superseded_by == "f2"


def test_schema_has_every_table():
    sql = (Path(__file__).parents[1] / "app" / "schema.sql").read_text()
    for table in TABLES:
        assert f"create table if not exists claude.{table} (" in sql
