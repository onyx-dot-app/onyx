"""Migrations 4d900adc4242, c14c2689b392 and a4253e609025 build their indexes
plainly in the schema's migration transaction. A failure later in that
transaction undoes each step of the upgrade or downgrade. The upgrade and
downgrade wait out a writer that holds a table for a short time, and fail when
the writer holds it past the bounded lock wait."""

import logging
import threading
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
from onyx.db.engine import migration_lock_wait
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
DIRECTIONS = ["upgrade", "downgrade"]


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


def _module_at(start: str, revision: str) -> ModuleType:
    """Moves the database to `start` and returns the module of `revision`."""
    upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")
    downgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision=start)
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


@pytest.mark.parametrize("direction", DIRECTIONS)
@pytest.mark.parametrize(PARAMS, CASES)
def test_a_rollback_of_the_migration_transaction_undoes_each_step(
    engine: Engine,
    direction: str,
    previous: str,
    revision: str,
    columns: list[tuple[str, str]],
    indexes: list[str],
) -> None:
    added = [f"{table}.{column}" for table, column in columns] + indexes
    before, after = ([], added) if direction == "upgrade" else (added, [])
    module = _module_at(previous if direction == "upgrade" else revision, revision)
    with engine.connect() as conn:
        lock_timeout = conn.execute(text("SHOW lock_timeout")).scalar_one()
        with Operations.context(MigrationContext.configure(conn)):
            (module.upgrade if direction == "upgrade" else module.downgrade)()
        assert _existing(conn, columns, indexes) == after
        # Later revisions in the transaction keep the default lock timeout.
        assert conn.execute(text("SHOW lock_timeout")).scalar_one() == lock_timeout
        # A later revision of the same deploy fails.
        conn.rollback()
        assert _existing(conn, columns, indexes) == before


def _locked_table(direction: str, columns: list[tuple[str, str]]) -> str:
    """A table that the migration locks after it changes another table, when
    the revision changes more than one table."""
    return columns[-1][0] if direction == "upgrade" else columns[0][0]


@pytest.mark.parametrize("direction", DIRECTIONS)
@pytest.mark.parametrize(PARAMS, CASES)
def test_the_migration_waits_out_a_writer_that_holds_the_table_briefly(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    engine: Engine,
    direction: str,
    previous: str,
    revision: str,
    columns: list[tuple[str, str]],
    indexes: list[str],
) -> None:
    added = [f"{table}.{column}" for table, column in columns] + indexes
    after = added if direction == "upgrade" else []
    module = _module_at(previous if direction == "upgrade" else revision, revision)
    # A budget of about 4 s, in attempts of 100 ms.
    monkeypatch.setattr(migration_lock_wait, "LOCK_TIMEOUT", "100ms")
    monkeypatch.setattr(migration_lock_wait, "LOCK_ATTEMPTS", 20)
    monkeypatch.setattr(migration_lock_wait, "RETRY_DELAY_SECONDS", 0.1)
    table = _locked_table(direction, columns)
    with engine.connect() as writer, engine.connect() as conn:
        writer.execute(text(f"LOCK TABLE {table} IN ROW EXCLUSIVE MODE"))
        # Holds the table past the first attempt, and ends well in the budget.
        release = threading.Timer(0.5, writer.rollback)
        release.start()
        try:
            # Bounds the wait of a migration that has no lock timeout.
            conn.execute(text("SET statement_timeout = '10s'"))
            with caplog.at_level(
                logging.WARNING, logger=migration_lock_wait.logger.name
            ):
                with Operations.context(MigrationContext.configure(conn)):
                    (module.upgrade if direction == "upgrade" else module.downgrade)()
        finally:
            release.join()
        assert _existing(conn, columns, indexes) == after
    # The first attempt timed out behind the writer, so the change ran again.
    assert any(
        "timed out waiting for a lock" in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.parametrize("direction", DIRECTIONS)
@pytest.mark.parametrize(PARAMS, CASES)
def test_a_writer_that_holds_the_table_past_the_lock_wait_fails_the_migration(
    monkeypatch: pytest.MonkeyPatch,
    engine: Engine,
    direction: str,
    previous: str,
    revision: str,
    columns: list[tuple[str, str]],
    indexes: list[str],
) -> None:
    added = [f"{table}.{column}" for table, column in columns] + indexes
    before = [] if direction == "upgrade" else added
    module = _module_at(previous if direction == "upgrade" else revision, revision)
    monkeypatch.setattr(migration_lock_wait, "LOCK_TIMEOUT", "100ms")
    monkeypatch.setattr(migration_lock_wait, "LOCK_ATTEMPTS", 3)
    monkeypatch.setattr(migration_lock_wait, "RETRY_DELAY_SECONDS", 0.1)
    table = _locked_table(direction, columns)
    with engine.connect() as writer, engine.connect() as conn:
        writer.execute(text(f"LOCK TABLE {table} IN ROW EXCLUSIVE MODE"))
        # Bounds the wait of a migration that has no lock timeout.
        conn.execute(text("SET statement_timeout = '10s'"))
        with Operations.context(MigrationContext.configure(conn)):
            with pytest.raises(OperationalError, match="lock timeout"):
                (module.upgrade if direction == "upgrade" else module.downgrade)()
        conn.rollback()
        writer.rollback()
        assert _existing(conn, columns, indexes) == before
