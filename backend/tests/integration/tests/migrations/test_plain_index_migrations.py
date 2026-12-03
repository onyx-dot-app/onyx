"""Migrations 4d900adc4242, c14c2689b392 and a4253e609025 build their indexes
plainly in the schema's migration transaction. A failure later in that
transaction leaves no part of them, and a writer that holds a table past the
lock timeout fails the upgrade."""

from collections.abc import Generator
from pathlib import Path
from types import ModuleType

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, Engine, create_engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.pool import NullPool

from onyx.configs.app_configs import (
    POSTGRES_DB,
    POSTGRES_HOST,
    POSTGRES_PASSWORD,
    POSTGRES_PORT,
    POSTGRES_USER,
)
from onyx.db.engine.sql_engine import SYNC_DB_API, build_connection_string
from tests.integration.common_utils.reset import downgrade_postgres, upgrade_postgres

# (previous revision, revision, new (table, column) pairs, new indexes). Each
# new constraint of a revision belongs to one of its new columns, so a column
# that is gone takes its constraints with it.
CASES = [
    pytest.param(
        "c828aae2888b",
        "4d900adc4242",
        [("chat_artifact", "user_id")],
        ["ix_chat_artifact_user_id_updated_at"],
        id="chat_artifact_user_id",
    ),
    pytest.param(
        "78852b5a0db6",
        "c14c2689b392",
        [("chat_artifact", "index_status"), ("chat_artifact", "index_attempts")],
        ["ix_chat_artifact_index_pending"],
        id="chat_artifact_index_status",
    ),
    pytest.param(
        "ce6d912380d7",
        "a4253e609025",
        [
            ("chat_artifact_version", "preview_file_id"),
            ("user_file", "preview_file_id"),
        ],
        [
            "chat_artifact_version_preview_file_id_key",
            "user_file_preview_file_id_key",
            "ix_user_file_file_id",
        ],
        id="preview_file_id",
    ),
]
PARAMS = ("previous", "revision", "columns", "indexes")


@pytest.fixture
def engine() -> Generator[Engine, None, None]:
    engine = create_engine(
        build_connection_string(
            db=POSTGRES_DB,
            user=POSTGRES_USER,
            password=POSTGRES_PASSWORD,
            host=POSTGRES_HOST,
            port=POSTGRES_PORT,
            db_api=SYNC_DB_API,
        ),
        # Each connection closes on return, so no session setting outlives it.
        poolclass=NullPool,
    )
    try:
        yield engine
    finally:
        upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")
        engine.dispose()


def _module_at_previous_revision(previous: str, revision: str) -> ModuleType:
    """Moves the database to `previous` and returns the module of `revision`."""
    upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")
    downgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision=previous)
    scripts = ScriptDirectory(str(Path(__file__).resolve().parents[4] / "alembic"))
    script = scripts.get_revision(revision)
    assert script is not None
    return script.module


def _existing(
    conn: Connection, columns: list[tuple[str, str]], indexes: list[str]
) -> list[str]:
    """The given columns ("table.column") and indexes that exist."""
    found = [
        f"{table}.{column}"
        for table, column in columns
        if conn.execute(
            text(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_schema = current_schema() "
                "AND table_name = :table AND column_name = :column"
            ),
            {"table": table, "column": column},
        ).scalar_one()
    ]
    return found + [
        index
        for index in indexes
        if conn.execute(text("SELECT to_regclass(:index)"), {"index": index}).scalar()
        is not None
    ]


@pytest.mark.parametrize(PARAMS, CASES)
def test_a_rollback_of_the_migration_transaction_leaves_no_part(
    engine: Engine,
    previous: str,
    revision: str,
    columns: list[tuple[str, str]],
    indexes: list[str],
) -> None:
    module = _module_at_previous_revision(previous, revision)
    with engine.connect() as conn:
        lock_timeout = conn.execute(text("SHOW lock_timeout")).scalar_one()
        with Operations.context(MigrationContext.configure(conn)):
            module.upgrade()
        assert (
            _existing(conn, columns, indexes)
            == [f"{table}.{column}" for table, column in columns] + indexes
        )
        # Later revisions in the transaction keep the default lock timeout.
        assert conn.execute(text("SHOW lock_timeout")).scalar_one() == lock_timeout
        # A later revision of the same deploy fails.
        conn.rollback()
        assert _existing(conn, columns, indexes) == []


@pytest.mark.parametrize(PARAMS, CASES)
def test_a_writer_that_holds_the_table_past_the_lock_timeout_fails_the_upgrade(
    monkeypatch: pytest.MonkeyPatch,
    engine: Engine,
    previous: str,
    revision: str,
    columns: list[tuple[str, str]],
    indexes: list[str],
) -> None:
    module = _module_at_previous_revision(previous, revision)
    monkeypatch.setattr(module, "LOCK_TIMEOUT", "100ms")
    # The table of the last new column: the upgrade reaches its lock after it
    # changed the other tables.
    table = columns[-1][0]
    with engine.connect() as writer, engine.connect() as conn:
        writer.execute(text(f"LOCK TABLE {table} IN ROW EXCLUSIVE MODE"))
        # Bounds the wait of an upgrade that has no lock timeout.
        conn.execute(text("SET statement_timeout = '10s'"))
        with Operations.context(MigrationContext.configure(conn)):
            with pytest.raises(OperationalError, match="lock timeout"):
                module.upgrade()
        conn.rollback()
        writer.rollback()
        assert _existing(conn, columns, indexes) == []
