"""column_names against a real Postgres, compared with Inspector.get_columns."""

from collections.abc import Generator
from uuid import uuid4

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import NoSuchTableError
from sqlalchemy.schema import CreateSchema, DropSchema

from onyx.db.engine.migration_catalog import column_names


@pytest.fixture
def schema(isolated_engine: Engine) -> Generator[str, None, None]:
    name = f"Catalog_{uuid4().hex[:12]}"
    with isolated_engine.begin() as conn:
        conn.execute(CreateSchema(name))
        conn.execute(
            text(
                f'CREATE TABLE "{name}"."user" '
                '(id int, "Mixed Case" text, removed int, "order" int)'
            )
        )
        conn.execute(text(f'ALTER TABLE "{name}"."user" DROP COLUMN removed'))
    try:
        yield name
    finally:
        with isolated_engine.begin() as conn:
            conn.execute(DropSchema(name, cascade=True))


def test_matches_inspector_with_schema(isolated_engine: Engine, schema: str) -> None:
    with isolated_engine.connect() as conn:
        expected = {c["name"] for c in inspect(conn).get_columns("user", schema=schema)}
        assert column_names(conn, "user", schema) == expected
        assert expected == {"id", "Mixed Case", "order"}


def test_resolves_through_search_path(isolated_engine: Engine, schema: str) -> None:
    with isolated_engine.connect() as conn:
        conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
        assert column_names(conn, "user") == {"id", "Mixed Case", "order"}


def test_missing_table_raises(isolated_engine: Engine, schema: str) -> None:
    with isolated_engine.connect() as conn:
        with pytest.raises(NoSuchTableError):
            column_names(conn, "absent", schema)
