"""Migrations 3951a74ef078 and f9f6abda4011 build their index_attempt_errors
indexes inside the schema's migration transaction. From each state that a
failed concurrent build of these revisions can leave, the upgrade changes
nothing until its transaction commits, and then leaves one valid index. The
upgrade and downgrade wait for a writer that holds the table for a short
time. A writer that outlasts the lock wait fails them, and the rollback
leaves the table as it was."""

import importlib.util
import logging
from collections.abc import Callable, Generator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Literal, get_args

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.pool import NullPool

from onyx.configs.app_configs import (
    POSTGRES_HOST,
    POSTGRES_PASSWORD,
    POSTGRES_PORT,
    POSTGRES_USER,
)
from onyx.db.engine import migration_lock_wait
from onyx.db.engine.sql_engine import SYNC_DB_API, build_connection_string
from onyx.db.enums import CCPairRunKind, IndexAttemptErrorResolvedReason
from tests.integration.common_utils.reset import downgrade_postgres, upgrade_postgres

# The revision before f9f6abda4011, after 3951a74ef078.
START_REVISION = "c4e1a7d2b9f3"
VERSIONS = Path(__file__).resolve().parents[4] / "alembic" / "versions"
UNRESOLVED_FILE = "3951a74ef078_add_partial_index_on_unresolved_index_.py"
RESOLUTION_FILE = "f9f6abda4011_add_resolution_to_index_attempt_errors.py"
UNRESOLVED_INDEX = "ix_index_attempt_errors_unresolved_cc_pair_document"
RESOLUTION_INDEX = "ix_index_attempt_errors_resolved_by_index_attempt_id"
RESOLUTION_COLUMNS = ("resolved_reason", "resolved_by_index_attempt_id", "resolved_at")
SEEDED_PAIR_NAME = "iae-backfill"
Direction = Literal["upgrade", "downgrade"]
INDEX_NAMES = {UNRESOLVED_FILE: UNRESOLVED_INDEX, RESOLUTION_FILE: RESOLUTION_INDEX}
INDEX_SQL = {
    UNRESOLVED_INDEX: "(connector_credential_pair_id, document_id) "
    "WHERE (NOT is_resolved)",
    RESOLUTION_INDEX: "(resolved_by_index_attempt_id) "
    "WHERE (resolved_by_index_attempt_id IS NOT NULL)",
}


@pytest.fixture(scope="module")
def engine() -> Generator[Engine, None, None]:
    downgrade_postgres(
        database="postgres", config_name="alembic", revision="base", clear_data=True
    )
    upgrade_postgres(
        database="postgres", config_name="alembic", revision=START_REVISION
    )
    engine = create_engine(
        build_connection_string(
            db="postgres",
            user=POSTGRES_USER,
            password=POSTGRES_PASSWORD,
            host=POSTGRES_HOST,
            port=POSTGRES_PORT,
            db_api=SYNC_DB_API,
        ),
        # Migration code changes session state; no connection goes back to a pool.
        poolclass=NullPool,
    )
    try:
        yield engine
    finally:
        upgrade_postgres(database="postgres", config_name="alembic", revision="head")
        engine.dispose()


@pytest.fixture(autouse=True)
def _restore_start_state(engine: Engine) -> Generator[None, None, None]:
    """Each test starts at START_REVISION's schema and leaves it there."""
    try:
        yield
    finally:
        _drop_resolution_columns(engine)
        _migrate(engine, _load_migration(UNRESOLVED_FILE).upgrade, commit=True)


def _load_migration(file_name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        file_name.removesuffix(".py"), VERSIONS / file_name
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _drop_resolution_columns(engine: Engine) -> None:
    with engine.begin() as conn:
        for column in RESOLUTION_COLUMNS:
            conn.execute(
                text(f"ALTER TABLE index_attempt_errors DROP COLUMN IF EXISTS {column}")
            )


def _state(engine: Engine) -> tuple[list[tuple[str, bool, str]], list[str]]:
    """The two indexes (name, valid, definition) and the resolution columns."""
    with engine.connect() as conn:
        indexes = [
            (name, valid, definition)
            for name, valid, definition in conn.execute(
                text(
                    "SELECT c.relname, i.indisvalid, pg_get_indexdef(i.indexrelid) "
                    "FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
                    "WHERE i.indrelid = 'index_attempt_errors'::regclass "
                    "AND c.relname IN (:unresolved, :resolution) ORDER BY c.relname"
                ),
                {"unresolved": UNRESOLVED_INDEX, "resolution": RESOLUTION_INDEX},
            )
        ]
        columns = list(
            conn.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = current_schema() "
                    "AND table_name = 'index_attempt_errors' "
                    "AND column_name IN :names ORDER BY column_name"
                ).bindparams(names=RESOLUTION_COLUMNS),
            ).scalars()
        )
    return indexes, columns


def _drop_index(engine: Engine, name: str) -> None:
    with engine.begin() as conn:
        conn.execute(text(f"DROP INDEX IF EXISTS {name}"))


def _leave_invalid_index(engine: Engine, name: str) -> None:
    """The INVALID index that a CREATE INDEX CONCURRENTLY leaves when it times
    out while a writer holds the table."""
    _drop_index(engine, name)
    with (
        engine.connect() as writer,
        engine.connect().execution_options(isolation_level="AUTOCOMMIT") as builder,
    ):
        writer.execute(text("LOCK TABLE index_attempt_errors IN ROW EXCLUSIVE MODE"))
        builder.execute(text("SET lock_timeout = '100ms'"))
        try:
            with pytest.raises(OperationalError):
                builder.execute(
                    text(
                        f"CREATE INDEX CONCURRENTLY {name} ON index_attempt_errors "
                        f"{INDEX_SQL[name]}"
                    )
                )
        finally:
            builder.execute(text("RESET lock_timeout"))
            writer.rollback()


def _migrate(engine: Engine, step: Callable[[], None], commit: bool) -> None:
    """Runs a migration's upgrade or downgrade in one transaction."""
    with engine.connect() as conn:
        lock_timeout = conn.execute(text("SHOW lock_timeout")).scalar_one()
        with Operations.context(MigrationContext.configure(conn)):
            step()
        assert conn.execute(text("SHOW lock_timeout")).scalar_one() == lock_timeout
        if commit:
            conn.commit()
        else:
            conn.rollback()


def _commit_resolution_columns(engine: Engine) -> None:
    """Commits f9f6abda4011's columns and a valid index, with the revision
    unstamped. A failed concurrent build leaves the same columns."""
    _migrate(engine, _load_migration(RESOLUTION_FILE).upgrade, commit=True)


# The steps that build each starting state.
_STATE_STEPS: dict[str, Callable[[Engine], None]] = {
    "drop the unresolved index": lambda engine: _drop_index(engine, UNRESOLVED_INDEX),
    "leave an INVALID unresolved index": lambda engine: _leave_invalid_index(
        engine, UNRESOLVED_INDEX
    ),
    "commit the resolution columns": _commit_resolution_columns,
    "drop the resolution index": lambda engine: _drop_index(engine, RESOLUTION_INDEX),
    "leave an INVALID resolution index": lambda engine: _leave_invalid_index(
        engine, RESOLUTION_INDEX
    ),
}


@pytest.mark.parametrize(
    "file_name,steps",
    [
        pytest.param(
            UNRESOLVED_FILE, ["drop the unresolved index"], id="unresolved-absent"
        ),
        pytest.param(
            UNRESOLVED_FILE,
            ["leave an INVALID unresolved index"],
            id="unresolved-invalid",
        ),
        pytest.param(UNRESOLVED_FILE, [], id="unresolved-valid"),
        pytest.param(RESOLUTION_FILE, [], id="resolution-clean"),
        pytest.param(
            RESOLUTION_FILE,
            ["commit the resolution columns", "drop the resolution index"],
            id="resolution-columns-without-index",
        ),
        pytest.param(
            RESOLUTION_FILE,
            ["commit the resolution columns", "leave an INVALID resolution index"],
            id="resolution-columns-and-invalid-index",
        ),
        pytest.param(
            RESOLUTION_FILE,
            ["commit the resolution columns"],
            id="resolution-columns-and-valid-index",
        ),
    ],
)
def test_upgrade_converges_in_the_migration_transaction(
    engine: Engine, file_name: str, steps: list[str]
) -> None:
    for step in steps:
        _STATE_STEPS[step](engine)
    start = _state(engine)
    migration = _load_migration(file_name)

    _migrate(engine, migration.upgrade, commit=False)
    assert _state(engine) == start

    _migrate(engine, migration.upgrade, commit=True)
    indexes, columns = _state(engine)
    index = next(i for i in indexes if i[0] == INDEX_NAMES[file_name])
    assert index[1] is True
    assert index[2].endswith(INDEX_SQL[INDEX_NAMES[file_name]])
    if file_name == RESOLUTION_FILE:
        assert columns == sorted(RESOLUTION_COLUMNS)
        with engine.connect() as conn:
            foreign_keys = conn.execute(
                text(
                    "SELECT count(*) FROM pg_constraint WHERE contype = 'f' "
                    "AND conrelid = 'index_attempt_errors'::regclass "
                    "AND conkey = ARRAY[(SELECT attnum FROM pg_attribute "
                    "WHERE attrelid = 'index_attempt_errors'::regclass "
                    "AND attname = 'resolved_by_index_attempt_id')]"
                )
            ).scalar_one()
        assert foreign_keys == 1


def _locked_migration(
    engine: Engine,
    file_name: str,
    direction: Direction,
    monkeypatch: pytest.MonkeyPatch,
    lock_attempts: int,
) -> Callable[[], None]:
    """Sets the start state of the case, shortens the lock wait budget, and
    returns the upgrade or downgrade to run."""
    if direction == "upgrade" and file_name == UNRESOLVED_FILE:
        _drop_index(engine, UNRESOLVED_INDEX)
    if direction == "downgrade" and file_name == RESOLUTION_FILE:
        _commit_resolution_columns(engine)
    monkeypatch.setattr(migration_lock_wait, "LOCK_TIMEOUT", "100ms")
    monkeypatch.setattr(migration_lock_wait, "LOCK_ATTEMPTS", lock_attempts)
    monkeypatch.setattr(migration_lock_wait, "RETRY_DELAY_SECONDS", 0.1)
    migration = _load_migration(file_name)
    return migration.upgrade if direction == "upgrade" else migration.downgrade


def _lock_retries(caplog: pytest.LogCaptureFixture) -> int:
    return sum("timed out waiting for a lock" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("direction", get_args(Direction))
@pytest.mark.parametrize("file_name", [UNRESOLVED_FILE, RESOLUTION_FILE])
def test_migration_waits_for_a_writer_that_holds_index_attempt_errors_briefly(
    engine: Engine,
    file_name: str,
    direction: Direction,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A writer holds the table past one lock_timeout but ends within the
    wait budget: the upgrade or downgrade retries and completes."""
    run = _locked_migration(engine, file_name, direction, monkeypatch, 3)
    caplog.set_level(logging.WARNING, logger=migration_lock_wait.logger.name)

    with engine.connect() as writer, engine.connect() as conn:
        writer.execute(text("LOCK TABLE index_attempt_errors IN ROW EXCLUSIVE MODE"))
        # The writer ends during the delay after the first lock timeout.
        monkeypatch.setattr(
            migration_lock_wait,
            "time",
            SimpleNamespace(sleep=lambda _: writer.rollback()),
        )
        # Bounds the wait of a migration that has no lock timeout.
        conn.execute(text("SET statement_timeout = '10s'"))
        lock_timeout = conn.execute(text("SHOW lock_timeout")).scalar_one()
        with Operations.context(MigrationContext.configure(conn)):
            run()
        assert conn.execute(text("SHOW lock_timeout")).scalar_one() == lock_timeout
        conn.commit()

    assert _lock_retries(caplog) == 1
    indexes, columns = _state(engine)
    names = [name for name, _, _ in indexes]
    assert (INDEX_NAMES[file_name] in names) == (direction == "upgrade")
    if file_name == RESOLUTION_FILE:
        assert columns == (sorted(RESOLUTION_COLUMNS) if direction == "upgrade" else [])


@pytest.mark.parametrize("direction", get_args(Direction))
@pytest.mark.parametrize("file_name", [UNRESOLVED_FILE, RESOLUTION_FILE])
def test_migration_fails_cleanly_while_a_writer_outlasts_the_lock_wait(
    engine: Engine,
    file_name: str,
    direction: Direction,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A writer outlasts every lock wait attempt: the upgrade or downgrade
    fails, its rollback leaves the table as it was, and a rerun after the
    writer ends completes."""
    run = _locked_migration(engine, file_name, direction, monkeypatch, 3)
    caplog.set_level(logging.WARNING, logger=migration_lock_wait.logger.name)
    start = _state(engine)

    with engine.connect() as writer, engine.connect() as conn:
        writer.execute(text("LOCK TABLE index_attempt_errors IN ROW EXCLUSIVE MODE"))
        # Bounds the wait of a migration that has no lock timeout.
        conn.execute(text("SET statement_timeout = '10s'"))
        with Operations.context(MigrationContext.configure(conn)):
            with pytest.raises(OperationalError, match="lock timeout"):
                run()
        conn.rollback()
        writer.rollback()
    assert _lock_retries(caplog) == 2
    assert _state(engine) == start

    _migrate(engine, run, commit=True)
    names = [name for name, _, _ in _state(engine)[0]]
    assert (INDEX_NAMES[file_name] in names) == (direction == "upgrade")


def _seed_errors_under_a_resolved_run(engine: Engine) -> tuple[int, int, datetime]:
    """An indexing run resolved by an admin, with one error filed before the
    resolution and one after. Returns (before id, after id, resolution time)."""
    resolved_at = datetime.now(timezone.utc).replace(microsecond=0)
    with engine.begin() as conn:
        connector_id = conn.execute(
            text(
                "INSERT INTO connector (name, source, connector_specific_config) "
                "VALUES (:name, 'WEB', '{}') RETURNING id"
            ),
            {"name": SEEDED_PAIR_NAME},
        ).scalar_one()
        credential_id = conn.execute(
            text("INSERT INTO credential (admin_public) VALUES (true) RETURNING id")
        ).scalar_one()
        cc_pair_id = conn.execute(
            text(
                "INSERT INTO connector_credential_pair (connector_id, credential_id, "
                "name, status, access_type, total_docs_indexed) VALUES "
                "(:connector_id, :credential_id, :name, 'ACTIVE', 'PUBLIC', 0) "
                "RETURNING id"
            ),
            {
                "connector_id": connector_id,
                "credential_id": credential_id,
                "name": SEEDED_PAIR_NAME,
            },
        ).scalar_one()
        attempt_id = conn.execute(
            text(
                "INSERT INTO index_attempt (connector_credential_pair_id, "
                "from_beginning, status) VALUES (:cc_pair_id, false, 'FAILED') "
                "RETURNING id"
            ),
            {"cc_pair_id": cc_pair_id},
        ).scalar_one()
        error_ids = [
            conn.execute(
                text(
                    "INSERT INTO index_attempt_errors (connector_credential_pair_id, "
                    "index_attempt_id, failure_message, is_resolved, time_created) "
                    "VALUES (:cc_pair_id, :attempt_id, 'failed', false, :created) "
                    "RETURNING id"
                ),
                {
                    "cc_pair_id": cc_pair_id,
                    "attempt_id": attempt_id,
                    "created": created,
                },
            ).scalar_one()
            for created in (
                resolved_at - timedelta(minutes=1),
                resolved_at + timedelta(minutes=1),
            )
        ]
        conn.execute(
            text(
                "INSERT INTO cc_pair_run_resolution (cc_pair_id, run_kind, attempt_id, "
                "resolved_at) VALUES (:cc_pair_id, :run_kind, :attempt_id, :resolved_at)"
            ),
            {
                "cc_pair_id": cc_pair_id,
                "run_kind": CCPairRunKind.INDEXING.value,
                "attempt_id": attempt_id,
                "resolved_at": resolved_at,
            },
        )
    return error_ids[0], error_ids[1], resolved_at


def _seeded_errors(engine: Engine) -> list[tuple[int, bool, datetime]]:
    with engine.connect() as conn:
        return [
            (error_id, is_resolved, created)
            for error_id, is_resolved, created in conn.execute(
                text(
                    "SELECT e.id, e.is_resolved, e.time_created "
                    "FROM index_attempt_errors e JOIN connector_credential_pair p "
                    "ON p.id = e.connector_credential_pair_id "
                    "WHERE p.name = :name ORDER BY e.id"
                ),
                {"name": SEEDED_PAIR_NAME},
            )
        ]


def _delete_seeded_rows(engine: Engine) -> None:
    with engine.begin() as conn:
        pairs = conn.execute(
            text(
                "SELECT id, connector_id, credential_id FROM connector_credential_pair "
                "WHERE name = :name"
            ),
            {"name": SEEDED_PAIR_NAME},
        ).all()
        for cc_pair_id, connector_id, credential_id in pairs:
            params = {
                "cc_pair_id": cc_pair_id,
                "connector_id": connector_id,
                "credential_id": credential_id,
            }
            for statement in (
                "DELETE FROM cc_pair_run_resolution WHERE cc_pair_id = :cc_pair_id",
                "DELETE FROM index_attempt_errors "
                "WHERE connector_credential_pair_id = :cc_pair_id",
                "DELETE FROM index_attempt "
                "WHERE connector_credential_pair_id = :cc_pair_id",
                "DELETE FROM connector_credential_pair WHERE id = :cc_pair_id",
                "DELETE FROM connector WHERE id = :connector_id",
                "DELETE FROM credential WHERE id = :credential_id",
            ):
                conn.execute(text(statement), params)


def test_backfill_closes_errors_filed_by_their_run_resolution(engine: Engine) -> None:
    """A rolled-back upgrade leaves the seeded errors as they were; one upgrade to
    head closes only the error filed by the time the admin resolved the run."""
    before_id, after_id, resolved_at = _seed_errors_under_a_resolved_run(engine)
    try:
        seeded = _seeded_errors(engine)
        _migrate(engine, _load_migration(RESOLUTION_FILE).upgrade, commit=False)
        assert _state(engine)[1] == []
        assert _seeded_errors(engine) == seeded

        upgrade_postgres(database="postgres", config_name="alembic", revision="head")
        with engine.connect() as conn:
            rows = {
                error_id: (reason, closed_at)
                for error_id, reason, closed_at in conn.execute(
                    text(
                        "SELECT id, resolved_reason, resolved_at "
                        "FROM index_attempt_errors WHERE id IN (:before, :after)"
                    ),
                    {"before": before_id, "after": after_id},
                )
            }
        assert rows == {
            before_id: (
                IndexAttemptErrorResolvedReason.WITHOUT_RETRY.value,
                resolved_at,
            ),
            after_id: (None, None),
        }
    finally:
        _delete_seeded_rows(engine)
        downgrade_postgres(
            database="postgres", config_name="alembic", revision=START_REVISION
        )
