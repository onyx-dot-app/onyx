"""Migrations 0437efc9ed01 and 1a72785a4e97: user_usage records the model
configuration id, the current month and week are backfilled where (model,
provider) names exactly one configuration, and the user and system dedup
indexes key on the id. The downgrade folds rows that differ only by id back
into one."""

import importlib.util
import logging
from collections.abc import Callable, Generator
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path
from types import ModuleType
from uuid import UUID, uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Connection, Engine, create_engine, text
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError
from sqlalchemy.pool import NullPool

from onyx.configs.app_configs import (
    POSTGRES_HOST,
    POSTGRES_PASSWORD,
    POSTGRES_PORT,
    POSTGRES_USER,
)
from onyx.db.engine import migration_lock_wait
from onyx.db.engine.sql_engine import SYNC_DB_API, build_connection_string
from tests.integration.common_utils.reset import downgrade_postgres, upgrade_postgres

PREVIOUS_REVISION = "b7d2e4f1a9c3"
COLUMN_REVISION = "0437efc9ed01"
INDEX_REVISION = "1a72785a4e97"

MIGRATION_PATH = (
    Path(__file__).resolve().parents[4]
    / "alembic"
    / "versions"
    / f"{INDEX_REVISION}_key_usage_dedup_indexes_by_model_configuration.py"
)
_USER_OLD = "user_id, window_start, model, flow, provider, incognito"
_USER_NEW = f"{_USER_OLD}, COALESCE(model_configuration_id, 0)"
_SYSTEM_NEW = (
    "system_attribution, window_start, model, flow, provider, "
    "COALESCE(model_configuration_id, 0)"
)


def _engine() -> Engine:
    return create_engine(
        build_connection_string(
            db="postgres",
            user=POSTGRES_USER,
            password=POSTGRES_PASSWORD,
            host=POSTGRES_HOST,
            port=POSTGRES_PORT,
            db_api=SYNC_DB_API,
        ),
        # The tests run migrations in-process and set session state.
        poolclass=NullPool,
    )


def _current_month_start() -> datetime:
    return datetime.now(timezone.utc).replace(
        day=1, hour=0, minute=0, second=0, microsecond=0
    )


def _current_week_start() -> datetime:
    today = datetime.now(timezone.utc).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return today - timedelta(days=today.weekday())


def _insert_user(engine: Engine) -> UUID:
    user_id = uuid4()
    with engine.begin() as conn:
        conn.execute(
            text(
                'INSERT INTO "user" (id, email, hashed_password, is_active, '
                "is_superuser, is_verified) "
                "VALUES (:id, :email, '', true, false, true)"
            ),
            {"id": user_id, "email": f"usage-migration-{user_id}@example.com"},
        )
    return user_id


def _insert_provider(engine: Engine, name: str, provider: str) -> int:
    with engine.begin() as conn:
        return conn.execute(
            text(
                "INSERT INTO llm_provider (name, provider) VALUES (:name, :provider) "
                "RETURNING id"
            ),
            {"name": name, "provider": provider},
        ).scalar_one()


def _insert_model(engine: Engine, provider_id: int, name: str) -> int:
    with engine.begin() as conn:
        return conn.execute(
            text(
                "INSERT INTO model_configuration (llm_provider_id, name, is_visible) "
                "VALUES (:provider_id, :name, true) RETURNING id"
            ),
            {"provider_id": provider_id, "name": name},
        ).scalar_one()


def _insert_usage(
    engine: Engine,
    user_id: UUID | None,
    model: str,
    provider: str,
    window_start: datetime,
    tokens: int,
    model_configuration_id: int | None = None,
    flow: str = "CHAT",
) -> int:
    """A USER row for ``user_id``, or an attributed SYSTEM row when it is None."""
    columns = (
        "user_id, actor_kind, system_attribution, window_start, model, flow, "
        "provider, input_tokens, output_tokens"
    )
    values = (
        ":user_id, :actor_kind, :system_attribution, :window_start, :model, "
        ":flow, :provider, :tokens, 0"
    )
    params: dict[str, object] = {
        "user_id": user_id,
        "actor_kind": "USER" if user_id else "SYSTEM",
        "system_attribution": None if user_id else "ATTRIBUTED",
        "window_start": window_start,
        "model": model,
        "flow": flow,
        "provider": provider,
        "tokens": tokens,
    }
    if model_configuration_id is not None:
        columns += ", model_configuration_id"
        values += ", :model_configuration_id"
        params["model_configuration_id"] = model_configuration_id
    with engine.begin() as conn:
        return conn.execute(
            text(f"INSERT INTO user_usage ({columns}) VALUES ({values}) RETURNING id"),
            params,
        ).scalar_one()


def _sonnet_tokens(
    engine: Engine, actor_kind: str, window_start: datetime
) -> list[int]:
    with engine.connect() as conn:
        return list(
            conn.execute(
                text(
                    "SELECT input_tokens FROM user_usage WHERE model = 'claude-sonnet' "
                    "AND flow = 'CHAT' AND actor_kind = :actor_kind "
                    "AND window_start = :window_start"
                ),
                {"actor_kind": actor_kind, "window_start": window_start},
            ).scalars()
        )


def _usage_model_id(engine: Engine, usage_id: int) -> int | None:
    with engine.connect() as conn:
        return conn.execute(
            text("SELECT model_configuration_id FROM user_usage WHERE id = :id"),
            {"id": usage_id},
        ).scalar_one()


def _index_defs(engine: Engine) -> list[str]:
    with engine.connect() as conn:
        return list(
            conn.execute(
                text(
                    "SELECT indexdef FROM pg_indexes WHERE tablename = 'user_usage' "
                    "AND indexname IN ('uq_user_usage_dims', 'uq_system_usage_dims')"
                )
            ).scalars()
        )


@pytest.fixture(scope="module")
def engine() -> Generator[Engine, None, None]:
    downgrade_postgres(
        database="postgres", config_name="alembic", revision="base", clear_data=True
    )
    upgrade_postgres(
        database="postgres", config_name="alembic", revision=PREVIOUS_REVISION
    )
    engine = _engine()
    try:
        yield engine
    finally:
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM user_usage"))
            conn.execute(
                text("DELETE FROM \"user\" WHERE email LIKE 'usage-migration-%'")
            )
        upgrade_postgres(database="postgres", config_name="alembic", revision="head")
        engine.dispose()


def test_backfill_index_swap_and_downgrade(engine: Engine) -> None:
    user_id = _insert_user(engine)
    unique_provider_id = _insert_provider(engine, "anthropic-main", "anthropic")
    sonnet_id = _insert_model(engine, unique_provider_id, "claude-sonnet")
    # Two openai providers both configure gpt-5: (model, provider) is ambiguous.
    for provider_name in ("openai-a", "openai-b"):
        _insert_model(
            engine, _insert_provider(engine, provider_name, "openai"), "gpt-5"
        )

    month_start = _current_month_start()
    week_start = _current_week_start()
    this_month = _insert_usage(
        engine, user_id, "claude-sonnet", "anthropic", month_start, 10
    )
    # A week that began last month is still covered.
    this_week = _insert_usage(
        engine, user_id, "claude-sonnet", "anthropic", week_start, 10, flow="SEARCH"
    )
    before_both = _insert_usage(
        engine,
        user_id,
        "claude-sonnet",
        "anthropic",
        min(month_start, week_start) - timedelta(days=1),
        10,
    )
    ambiguous = _insert_usage(engine, user_id, "gpt-5", "openai", month_start, 10)
    system_row = _insert_usage(
        engine, None, "claude-sonnet", "anthropic", month_start, 10
    )

    upgrade_postgres(
        database="postgres", config_name="alembic", revision=INDEX_REVISION
    )

    assert _usage_model_id(engine, this_month) == sonnet_id
    assert _usage_model_id(engine, this_week) == sonnet_id
    assert _usage_model_id(engine, system_row) == sonnet_id
    assert _usage_model_id(engine, before_both) is None
    assert _usage_model_id(engine, ambiguous) is None
    index_defs = _index_defs(engine)
    assert len(index_defs) == 2
    assert all("COALESCE(model_configuration_id, 0)" in d for d in index_defs)

    # The same dims and id still collide, for users and for the system.
    for actor in (user_id, None):
        with pytest.raises(IntegrityError):
            _insert_usage(
                engine,
                actor,
                "claude-sonnet",
                "anthropic",
                month_start,
                1,
                model_configuration_id=sonnet_id,
            )

    # A second configuration with the same (model, provider) gets its own row.
    other_sonnet_id = _insert_model(
        engine, _insert_provider(engine, "anthropic-alt", "anthropic"), "claude-sonnet"
    )
    for actor in (user_id, None):
        _insert_usage(
            engine,
            actor,
            "claude-sonnet",
            "anthropic",
            month_start,
            5,
            model_configuration_id=other_sonnet_id,
        )
    assert sorted(_sonnet_tokens(engine, "USER", month_start)) == [5, 10]
    assert sorted(_sonnet_tokens(engine, "SYSTEM", month_start)) == [5, 10]

    downgrade_postgres(
        database="postgres", config_name="alembic", revision=PREVIOUS_REVISION
    )

    assert _sonnet_tokens(engine, "USER", month_start) == [15]
    assert _sonnet_tokens(engine, "SYSTEM", month_start) == [15]
    assert not any("model_configuration_id" in d for d in _index_defs(engine))

    upgrade_postgres(database="postgres", config_name="alembic", revision="head")
    assert all("COALESCE(model_configuration_id, 0)" in d for d in _index_defs(engine))


def _load_migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "usage_index_migration", MIGRATION_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _at_revision(revision: str) -> None:
    downgrade_postgres(
        database="postgres", config_name="alembic", revision=PREVIOUS_REVISION
    )
    upgrade_postgres(database="postgres", config_name="alembic", revision=revision)


def _dedup_indexes(engine: Engine) -> list[tuple[str, bool, str]]:
    with engine.connect() as conn:
        return [
            (name, valid, definition)
            for name, valid, definition in conn.execute(
                text(
                    "SELECT c.relname, i.indisvalid, pg_get_indexdef(i.indexrelid) "
                    "FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
                    "WHERE i.indrelid = 'user_usage'::regclass "
                    "AND c.relname LIKE 'uq_%usage_dims%' ORDER BY c.relname"
                )
            )
        ]


def _create_user_index(engine: Engine, name: str, columns: str) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                f"CREATE UNIQUE INDEX {name} ON user_usage ({columns}) "
                "WHERE actor_kind = 'USER'"
            )
        )


def _drop_user_index(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(text("DROP INDEX uq_user_usage_dims"))


def _leave_invalid_user_index(engine: Engine, name: str) -> None:
    """A CREATE INDEX CONCURRENTLY that times out while a writer holds the table
    leaves an INVALID index."""
    with (
        engine.connect() as writer,
        engine.connect().execution_options(isolation_level="AUTOCOMMIT") as builder,
    ):
        writer.execute(text("LOCK TABLE user_usage IN ROW EXCLUSIVE MODE"))
        builder.execute(text("SET lock_timeout = '100ms'"))
        with pytest.raises(OperationalError):
            builder.execute(
                text(
                    f"CREATE UNIQUE INDEX CONCURRENTLY {name} ON user_usage "
                    f"({_USER_NEW}) WHERE actor_kind = 'USER'"
                )
            )
        builder.execute(text("RESET lock_timeout"))
        writer.rollback()


def _upgrade(engine: Engine, migration: ModuleType, commit: bool) -> None:
    with engine.connect() as conn:
        lock_timeout = conn.execute(text("SHOW lock_timeout")).scalar_one()
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
        assert conn.execute(text("SHOW lock_timeout")).scalar_one() == lock_timeout
        if not commit:
            conn.rollback()
            return
        conn.execute(
            text("UPDATE alembic_version SET version_num = :revision"),
            {"revision": INDEX_REVISION},
        )
        conn.commit()


def _assert_new_indexes_only(engine: Engine) -> None:
    indexes = _dedup_indexes(engine)
    assert [(name, valid) for name, valid, _ in indexes] == [
        ("uq_system_usage_dims", True),
        ("uq_user_usage_dims", True),
    ]
    assert f"({_SYSTEM_NEW})" in indexes[0][2]
    assert f"({_USER_NEW})" in indexes[1][2]


@pytest.mark.parametrize(
    "steps",
    [
        pytest.param([], id="old-indexes"),
        pytest.param(
            [partial(_leave_invalid_user_index, name="uq_user_usage_dims_swap")],
            id="invalid-leftover",
        ),
        pytest.param(
            [
                partial(
                    _create_user_index,
                    name="uq_user_usage_dims_swap",
                    columns=_USER_NEW,
                )
            ],
            id="valid-leftover",
        ),
        pytest.param(
            [
                partial(
                    _create_user_index,
                    name="uq_user_usage_dims_swap",
                    columns=_USER_OLD,
                )
            ],
            id="leftover-with-old-key",
        ),
        pytest.param(
            [
                _drop_user_index,
                partial(
                    _create_user_index,
                    name="uq_user_usage_dims_swap",
                    columns=_USER_NEW,
                ),
            ],
            id="partially-swapped",
        ),
        pytest.param(
            [
                _drop_user_index,
                partial(_leave_invalid_user_index, name="uq_user_usage_dims"),
                partial(
                    _create_user_index,
                    name="uq_user_usage_dims_swap",
                    columns=_USER_NEW,
                ),
            ],
            id="invalid-index-under-final-name",
        ),
        pytest.param(
            [
                _drop_user_index,
                partial(
                    _create_user_index, name="uq_user_usage_dims", columns=_USER_NEW
                ),
                partial(
                    _create_user_index,
                    name="uq_user_usage_dims_swap",
                    columns=_USER_NEW,
                ),
            ],
            id="new-index-and-leftover",
        ),
    ],
)
def test_upgrade_converges_in_the_migration_transaction(
    engine: Engine, steps: list[Callable[[Engine], None]]
) -> None:
    """From each state that a deploy or a failed concurrent build can leave, the
    upgrade changes nothing until its transaction commits, and then leaves
    exactly the two valid new indexes."""
    _at_revision(COLUMN_REVISION)
    for step in steps:
        step(engine)
    start = _dedup_indexes(engine)
    migration = _load_migration()

    _upgrade(engine, migration, commit=False)
    assert _dedup_indexes(engine) == start

    _upgrade(engine, migration, commit=True)
    _assert_new_indexes_only(engine)


@pytest.fixture
def lock_wait_retries(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> Generator[list[logging.LogRecord], None, None]:
    """Shortens the lock waits to 3 attempts of 100 ms, and returns the retry
    warnings as they are logged."""
    monkeypatch.setattr(migration_lock_wait, "LOCK_TIMEOUT", "100ms")
    monkeypatch.setattr(migration_lock_wait, "LOCK_ATTEMPTS", 3)
    monkeypatch.setattr(migration_lock_wait, "RETRY_DELAY_SECONDS", 0.1)
    # The test runner raises the alembic loggers to CRITICAL during a migration.
    caplog.set_level(logging.WARNING, logger=migration_lock_wait.logger.name)
    retries: list[logging.LogRecord] = []

    def record_retry(record: logging.LogRecord) -> bool:
        retries.append(record)
        return True

    migration_lock_wait.logger.addFilter(record_retry)
    yield retries
    migration_lock_wait.logger.removeFilter(record_retry)


_LOCK_WAIT_CASES = [
    pytest.param(PREVIOUS_REVISION, COLUMN_REVISION, id="upgrade-column"),
    pytest.param(COLUMN_REVISION, INDEX_REVISION, id="upgrade-indexes"),
    pytest.param(INDEX_REVISION, COLUMN_REVISION, id="downgrade-indexes"),
    pytest.param(COLUMN_REVISION, PREVIOUS_REVISION, id="downgrade-column"),
]
_REVISION_ORDER = [PREVIOUS_REVISION, COLUMN_REVISION, INDEX_REVISION]


def _usage_schema(engine: Engine) -> tuple[list[tuple[str, bool, str]], bool]:
    with engine.connect() as conn:
        has_column = conn.execute(
            text(
                "SELECT EXISTS (SELECT 1 FROM information_schema.columns "
                "WHERE table_name = 'user_usage' "
                "AND column_name = 'model_configuration_id')"
            )
        ).scalar_one()
    return _dedup_indexes(engine), has_column


def _hold_user_usage(writer: Connection) -> None:
    # The server ends the idle writer after 30 s, so a migration that waits
    # without a lock_timeout cannot hang the test.
    writer.execute(text("SET idle_in_transaction_session_timeout = '30s'"))
    writer.execute(text("LOCK TABLE user_usage IN ROW EXCLUSIVE MODE"))


@pytest.mark.parametrize(("start", "target"), _LOCK_WAIT_CASES)
def test_migration_waits_for_a_writer_that_releases_user_usage(
    engine: Engine, lock_wait_retries: list[logging.LogRecord], start: str, target: str
) -> None:
    """A writer holds user_usage past the first lock timeout and ends before
    the retry: the migration waits for it and completes."""
    _at_revision(target)
    expected = _usage_schema(engine)
    _at_revision(start)
    upgrade = _REVISION_ORDER.index(target) > _REVISION_ORDER.index(start)
    migrate = upgrade_postgres if upgrade else downgrade_postgres

    with engine.connect() as writer:
        _hold_user_usage(writer)

        def release(_record: logging.LogRecord) -> bool:
            writer.rollback()
            return True

        migration_lock_wait.logger.addFilter(release)
        try:
            migrate(database="postgres", config_name="alembic", revision=target)
        finally:
            migration_lock_wait.logger.removeFilter(release)

    assert len(lock_wait_retries) == 1
    assert _usage_schema(engine) == expected


@pytest.mark.parametrize(("start", "target"), _LOCK_WAIT_CASES)
def test_migration_fails_cleanly_while_a_writer_holds_user_usage(
    engine: Engine, lock_wait_retries: list[logging.LogRecord], start: str, target: str
) -> None:
    """A writer outlasts every lock wait: the migration fails after the last
    attempt, its rollback leaves user_usage as it was, and a rerun after the
    writer ends completes."""
    _at_revision(target)
    expected = _usage_schema(engine)
    _at_revision(start)
    before = _usage_schema(engine)
    upgrade = _REVISION_ORDER.index(target) > _REVISION_ORDER.index(start)
    migrate = upgrade_postgres if upgrade else downgrade_postgres

    with engine.connect() as writer:
        _hold_user_usage(writer)
        with pytest.raises(DBAPIError, match="lock timeout"):
            migrate(database="postgres", config_name="alembic", revision=target)
        writer.rollback()
    assert len(lock_wait_retries) == migration_lock_wait.LOCK_ATTEMPTS - 1
    assert _usage_schema(engine) == before

    migrate(database="postgres", config_name="alembic", revision=target)
    assert _usage_schema(engine) == expected


def test_upgrade_reruns_after_a_failure_left_the_column_committed(
    engine: Engine,
) -> None:
    """The column revision commits its column before Alembic records it. When a
    later revision in the same run fails, the rerun starts at the previous
    revision with the column already in place, and completes."""
    downgrade_postgres(
        database="postgres", config_name="alembic", revision=PREVIOUS_REVISION
    )
    with engine.begin() as conn:
        conn.execute(
            text("ALTER TABLE user_usage ADD COLUMN model_configuration_id INTEGER")
        )

    upgrade_postgres(
        database="postgres", config_name="alembic", revision=INDEX_REVISION
    )
    _assert_new_indexes_only(engine)
