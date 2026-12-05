"""Migrations c828aae2888b, 2f930589ddab, 4d900adc4242, c2caf6a8285c,
c14c2689b392 and a4253e609025 build their indexes plainly in the schema's
migration transaction. A failure later in that
transaction undoes each step of the upgrade or downgrade. The upgrade and
downgrade wait out a writer that holds a table for a short time, and fail when
the writer holds it past the bounded lock wait."""

from collections.abc import Generator
from pathlib import Path
from types import ModuleType, SimpleNamespace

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

AGENT_COLUMNS = [
    "invoking_tool_call_id",
    "source_response_id",
    "root_response_id",
    "max_steps",
    "total_timeout_s",
]

# (previous revision, revision, new (table, column) pairs, new indexes, the
# tables that a writer holds in the upgrade and the downgrade tests). Each new
# constraint of a revision belongs to one of its new columns, so a column that
# is gone takes its constraints with it. Where a revision changes more than one
# table, the held table is one that the migration locks after it changes
# another, so a retry must undo that change.
CASES = [
    pytest.param(
        "f7b1d4c6e5a0",
        "c828aae2888b",
        [],
        ["ix_document_doc_updated_at_id"],
        ("document", "document"),
        id="document_doc_updated_at",
    ),
    pytest.param(
        "7d675569f0bc",
        "2f930589ddab",
        [("chat_input", column) for column in AGENT_COLUMNS],
        [
            "ix_chat_input_invoking_tool_call_id",
            "ix_chat_input_source_response_id",
            "ix_chat_input_root_response_id",
            "ix_chat_message_parent_message_id",
            "ix_tool_call_parent_chat_message_id",
        ],
        ("chat_message", "chat_input"),
        id="agent_chat_inputs",
    ),
    pytest.param(
        "c828aae2888b",
        "4d900adc4242",
        [("chat_artifact", "user_id")],
        ["ix_chat_artifact_user_id_updated_at"],
        ("chat_artifact", "chat_artifact"),
        id="chat_artifact_user_id",
    ),
    pytest.param(
        "4d900adc4242",
        "c2caf6a8285c",
        [("integration", "api_app_id")],
        ["ix_integration_api_app_id"],
        ("integration", "integration"),
        id="api_app",
    ),
    pytest.param(
        "78852b5a0db6",
        "c14c2689b392",
        [("chat_artifact", "index_status"), ("chat_artifact", "index_attempts")],
        ["ix_chat_artifact_index_pending"],
        ("chat_artifact", "chat_artifact"),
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
        ("user_file", "chat_artifact_version"),
        id="preview_file_id",
    ),
]
PARAMS = ("previous", "revision", "columns", "indexes", "held")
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
    held: tuple[str, str],  # noqa: ARG001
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


@pytest.mark.parametrize("direction", DIRECTIONS)
@pytest.mark.parametrize(PARAMS, CASES)
def test_the_migration_waits_out_a_writer_that_holds_the_table_briefly(
    monkeypatch: pytest.MonkeyPatch,
    engine: Engine,
    direction: str,
    previous: str,
    revision: str,
    columns: list[tuple[str, str]],
    indexes: list[str],
    held: tuple[str, str],
) -> None:
    added = [f"{table}.{column}" for table, column in columns] + indexes
    after = added if direction == "upgrade" else []
    module = _module_at(previous if direction == "upgrade" else revision, revision)
    monkeypatch.setattr(migration_lock_wait, "LOCK_TIMEOUT", "100ms")
    monkeypatch.setattr(migration_lock_wait, "LOCK_ATTEMPTS", 3)
    table = held[0] if direction == "upgrade" else held[1]
    retries: list[float] = []
    with engine.connect() as writer, engine.connect() as conn:
        writer.execute(text(f"LOCK TABLE {table} IN ROW EXCLUSIVE MODE"))

        def end_the_writer(delay: float) -> None:
            retries.append(delay)
            writer.rollback()

        # The writer holds the table until the first retry delay.
        monkeypatch.setattr(
            migration_lock_wait, "time", SimpleNamespace(sleep=end_the_writer)
        )
        # Bounds the wait of a migration that has no lock timeout.
        conn.execute(text("SET statement_timeout = '10s'"))
        with Operations.context(MigrationContext.configure(conn)):
            (module.upgrade if direction == "upgrade" else module.downgrade)()
        assert _existing(conn, columns, indexes) == after
    assert retries == [migration_lock_wait.RETRY_DELAY_SECONDS]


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
    held: tuple[str, str],
) -> None:
    added = [f"{table}.{column}" for table, column in columns] + indexes
    before = [] if direction == "upgrade" else added
    module = _module_at(previous if direction == "upgrade" else revision, revision)
    monkeypatch.setattr(migration_lock_wait, "LOCK_TIMEOUT", "100ms")
    monkeypatch.setattr(migration_lock_wait, "LOCK_ATTEMPTS", 3)
    retries: list[float] = []
    monkeypatch.setattr(
        migration_lock_wait, "time", SimpleNamespace(sleep=retries.append)
    )
    table = held[0] if direction == "upgrade" else held[1]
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
    assert len(retries) == migration_lock_wait.LOCK_ATTEMPTS - 1


# (revision, index the old concurrent build can leave behind, its table, the
# NOT VALID constraints an interrupted run leaves).
PARTIAL_RUNS = [
    pytest.param(
        "c828aae2888b",
        "ix_document_doc_updated_at_id",
        [],
        id="document_doc_updated_at",
    ),
    pytest.param(
        "2f930589ddab", "ix_chat_message_parent_message_id", [], id="agent_chat_inputs"
    ),
    pytest.param(
        "c2caf6a8285c",
        "ix_integration_api_app_id",
        [
            "fk_integration_api_app",
            "ck_integration_single_kind_row",
            "ck_integration_action_source",
        ],
        id="api_app",
    ),
]


def _schema_state(conn: Connection) -> list[tuple[str, str, bool]]:
    """Each index definition and constraint of the schema, with whether it is valid."""
    indexes = conn.execute(
        text(
            "SELECT c.relname, pg_get_indexdef(i.indexrelid), i.indisvalid "
            "FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = current_schema() ORDER BY 1"
        )
    ).all()
    constraints = conn.execute(
        text(
            "SELECT con.conname, pg_get_constraintdef(con.oid), con.convalidated "
            "FROM pg_constraint con JOIN pg_namespace n ON n.oid = con.connamespace "
            "WHERE n.nspname = current_schema() ORDER BY 1"
        )
    ).all()
    return [tuple(row) for row in [*indexes, *constraints]]


@pytest.mark.parametrize("index_valid", [True, False], ids=["valid", "invalid"])
@pytest.mark.parametrize(("revision", "index", "not_valid"), PARTIAL_RUNS)
def test_an_upgrade_after_an_interrupted_concurrent_run_converges(
    engine: Engine,
    revision: str,
    index: str,
    not_valid: list[str],
    index_valid: bool,
) -> None:
    """An earlier concurrent run committed its columns and left the index
    valid or invalid, and the constraints NOT VALID, without recording the
    revision. The upgrade completes the revision, and the schema matches a
    full run."""
    module = _module_at(revision, revision)
    with engine.connect() as conn:
        expected = _schema_state(conn)
        if not index_valid:
            conn.execute(
                text(
                    "UPDATE pg_index SET indisvalid = false "
                    "WHERE indexrelid = to_regclass(:index)"
                ),
                {"index": index},
            )
        if not_valid:
            conn.execute(
                text(
                    "UPDATE pg_constraint SET convalidated = false "
                    "WHERE connamespace = current_schema()::regnamespace "
                    "AND conname = ANY(:names)"
                ),
                {"names": not_valid},
            )
        assert (_schema_state(conn) == expected) == (index_valid and not not_valid)
        with Operations.context(MigrationContext.configure(conn)):
            module.upgrade()
        assert _schema_state(conn) == expected
        conn.rollback()
