"""with_bounded_lock_wait against a real Postgres."""

import threading
import time
from collections.abc import Callable, Generator
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import Connection, Engine, create_engine, pool, text
from sqlalchemy.exc import DBAPIError, OperationalError

from onyx.db.engine import migration_lock_wait
from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait
from onyx.db.engine.sql_engine import SYNC_DB_API, build_connection_string

_RETRY_DELAY = 0.1


@pytest.fixture(autouse=True)
def short_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(migration_lock_wait, "LOCK_TIMEOUT", "100ms")
    monkeypatch.setattr(migration_lock_wait, "LOCK_ATTEMPTS", 3)
    monkeypatch.setattr(migration_lock_wait, "RETRY_DELAY_SECONDS", _RETRY_DELAY)


def _on_retry_delay(
    monkeypatch: pytest.MonkeyPatch, on_delay: Callable[[float], None]
) -> None:
    """Calls on_delay instead of sleeping for each retry delay."""
    monkeypatch.setattr(migration_lock_wait, "time", SimpleNamespace(sleep=on_delay))


@pytest.fixture
def engine() -> Generator[Engine, None, None]:
    engine = create_engine(
        build_connection_string(db_api=SYNC_DB_API), poolclass=pool.NullPool
    )
    yield engine
    engine.dispose()


@pytest.fixture
def table(engine: Engine) -> Generator[str, None, None]:
    name = f"lock_wait_probe_{uuid4().hex[:12]}"
    with engine.begin() as connection:
        connection.execute(text(f"CREATE TABLE {name} (id INT)"))
    yield name
    with engine.begin() as connection:
        connection.execute(text(f"DROP TABLE IF EXISTS {name}"))


@pytest.fixture
def other_table(engine: Engine) -> Generator[str, None, None]:
    name = f"lock_wait_other_{uuid4().hex[:12]}"
    with engine.begin() as connection:
        connection.execute(text(f"CREATE TABLE {name} (id INT)"))
    yield name
    with engine.begin() as connection:
        connection.execute(text(f"DROP TABLE IF EXISTS {name}"))


@pytest.fixture
def writer(engine: Engine, table: str) -> Generator[Connection, None, None]:
    """An open transaction that wrote to the table, so DDL on it waits."""
    connection = engine.connect()
    connection.execute(text(f"INSERT INTO {table} VALUES (1)"))
    yield connection
    connection.close()


def _counted(change: Callable[[], object]) -> tuple[Callable[[], None], list[int]]:
    calls: list[int] = []

    def counted_change() -> None:
        calls.append(len(calls) + 1)
        change()

    return counted_change, calls


def _add_column(connection: Connection, table: str) -> Callable[[], object]:
    return lambda: connection.execute(text(f"ALTER TABLE {table} ADD COLUMN c INT"))


def test_lock_timeout_is_retried_until_the_writer_ends(
    engine: Engine, table: str, writer: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    delays: list[float] = []

    def end_the_writer(delay: float) -> None:
        delays.append(delay)
        writer.rollback()

    _on_retry_delay(monkeypatch, end_the_writer)
    with engine.connect() as connection:
        change, calls = _counted(_add_column(connection, table))
        with_bounded_lock_wait(connection, change, "Altering the probe")
        connection.commit()
        columns = connection.execute(
            text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = :table ORDER BY ordinal_position"
            ),
            {"table": table},
        ).scalars()
        assert list(columns) == ["id", "c"]
    assert calls == [1, 2]
    assert delays == [_RETRY_DELAY]


def test_other_errors_are_raised_without_a_retry(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    delays: list[float] = []
    _on_retry_delay(monkeypatch, delays.append)
    with engine.connect() as connection:
        change, calls = _counted(lambda: connection.execute(text("SELECT 1 / 0")))
        with pytest.raises(DBAPIError, match="division by zero"):
            with_bounded_lock_wait(connection, change, "Dividing by zero")
        # The savepoint rollback keeps the transaction usable.
        assert connection.execute(text("SELECT 1")).scalar() == 1
    assert calls == [1]
    assert delays == []


def test_lock_timeout_on_the_last_attempt_is_raised(
    engine: Engine, table: str, writer: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    delays: list[float] = []
    _on_retry_delay(monkeypatch, delays.append)
    with engine.connect() as connection:
        change, calls = _counted(_add_column(connection, table))
        with pytest.raises(OperationalError, match="lock timeout"):
            with_bounded_lock_wait(connection, change, "Altering the probe")
    assert calls == [1, 2, 3]
    assert delays == [_RETRY_DELAY, _RETRY_DELAY]
    assert writer.in_transaction()


def test_lock_timeout_is_back_at_its_default_afterwards(engine: Engine) -> None:
    with engine.connect() as connection:
        default = connection.execute(text("SHOW lock_timeout")).scalar()
        with_bounded_lock_wait(connection, lambda: None, "Doing nothing")
        assert connection.execute(text("SHOW lock_timeout")).scalar() == default


def test_a_failed_attempt_leaves_no_part_of_the_change(
    engine: Engine, table: str, writer: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    _on_retry_delay(monkeypatch, lambda _delay: None)
    partial = f"{table}_partial"
    with engine.connect() as connection:

        def create_then_alter() -> None:
            connection.execute(text(f"CREATE TABLE {partial} (id INT)"))
            connection.execute(text(f"ALTER TABLE {table} ADD COLUMN c INT"))

        with pytest.raises(OperationalError, match="lock timeout"):
            with_bounded_lock_wait(connection, create_then_alter, "Creating a table")
        assert (
            connection.execute(
                text("SELECT to_regclass(:name)"), {"name": partial}
            ).scalar()
            is None
        )
    assert writer.in_transaction()


def test_deadlock_is_retried(
    engine: Engine,
    table: str,
    other_table: str,
    writer: Connection,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The writer wrote to table and waits for other_table, which the change
    locked. The change then alters table, which closes the cycle."""
    # Longer than the deadlock_timeout, so the deadlock check runs first.
    monkeypatch.setattr(migration_lock_wait, "LOCK_TIMEOUT", "10s")
    # The migration connection runs the deadlock check first, so Postgres
    # cancels its statement.
    writer.execute(text("SET deadlock_timeout = '30s'"))
    writer_pid = writer.execute(text("SELECT pg_backend_pid()")).scalar_one()
    writer_errors: list[BaseException] = []

    def lock_other_table() -> None:
        try:
            writer.execute(text(f"LOCK TABLE {other_table} IN ACCESS EXCLUSIVE MODE"))
        except BaseException as error:
            writer_errors.append(error)

    writer_thread = threading.Thread(target=lock_other_table)

    def end_the_writer(_delay: float) -> None:
        writer_thread.join(timeout=10)
        assert not writer_thread.is_alive()
        writer.rollback()

    _on_retry_delay(monkeypatch, end_the_writer)
    calls: list[int] = []
    with engine.connect() as observer, engine.connect() as connection:
        connection.execute(text("SET deadlock_timeout = '100ms'"))

        def lock_both_tables() -> None:
            calls.append(len(calls) + 1)
            connection.execute(
                text(f"LOCK TABLE {other_table} IN ACCESS EXCLUSIVE MODE")
            )
            if len(calls) == 1:
                writer_thread.start()
                deadline = time.monotonic() + 10
                while not observer.execute(
                    text(
                        "SELECT EXISTS (SELECT 1 FROM pg_locks "
                        "WHERE pid = :pid AND NOT granted)"
                    ),
                    {"pid": writer_pid},
                ).scalar_one():
                    assert time.monotonic() < deadline, "the writer never waited"
                    observer.rollback()
            connection.execute(text(f"ALTER TABLE {table} ADD COLUMN c INT"))

        try:
            with_bounded_lock_wait(connection, lock_both_tables, "Locking both tables")
        finally:
            if writer_thread.ident is not None:
                writer_thread.join(timeout=10)
        connection.commit()
        columns = connection.execute(
            text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = :table ORDER BY ordinal_position"
            ),
            {"table": table},
        ).scalars()
        assert list(columns) == ["id", "c"]
    assert calls == [1, 2]
    assert writer_errors == []
    assert "Locking both tables failed on a deadlock" in caplog.text
