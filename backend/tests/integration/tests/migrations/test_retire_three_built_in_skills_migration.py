"""Retiring the company-search, image-generation and browser built-in
skills deletes their rows, and the downgrade puts them back."""

from collections.abc import Generator

import pytest
from sqlalchemy import Connection, Engine, create_engine, text

from onyx.configs.app_configs import (
    POSTGRES_DB,
    POSTGRES_HOST,
    POSTGRES_PASSWORD,
    POSTGRES_PORT,
    POSTGRES_USER,
)
from onyx.db.engine.sql_engine import SYNC_DB_API, build_connection_string
from tests.integration.common_utils.reset import downgrade_postgres, upgrade_postgres

BEFORE = "6ab506e3279f"
_RETIRED = {"company-search", "image-generation", "browser"}


@pytest.fixture
def engine() -> Generator[Engine, None, None]:
    upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")
    downgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision=BEFORE)
    engine = create_engine(
        build_connection_string(
            db=POSTGRES_DB,
            user=POSTGRES_USER,
            password=POSTGRES_PASSWORD,
            host=POSTGRES_HOST,
            port=POSTGRES_PORT,
            db_api=SYNC_DB_API,
        )
    )
    try:
        yield engine
    finally:
        upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")
        engine.dispose()


def _built_ins(conn: Connection) -> set[str]:
    return set(
        conn.execute(
            text(
                "SELECT built_in_skill_id FROM skill "
                "WHERE built_in_skill_id IS NOT NULL"
            )
        ).scalars()
    )


def test_upgrade_deletes_the_retired_built_ins_and_keeps_pptx(
    engine: Engine,
) -> None:
    with engine.begin() as conn:
        for built_in_skill_id in _RETIRED | {"pptx"}:
            if built_in_skill_id not in _built_ins(conn):
                conn.execute(
                    text(
                        "INSERT INTO skill (id, name, description, built_in_skill_id) "
                        "VALUES (gen_random_uuid(), :id, 'd', :id)"
                    ),
                    {"id": built_in_skill_id},
                )

    upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")

    with engine.begin() as conn:
        built_ins = _built_ins(conn)
        assert "pptx" in built_ins
        assert not built_ins & _RETIRED


def test_downgrade_restores_the_retired_built_ins(engine: Engine) -> None:
    upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")

    downgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision=BEFORE)

    with engine.begin() as conn:
        assert _RETIRED <= _built_ins(conn)
