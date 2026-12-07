"""Migration 6f3e2a9c1b7d: each user's memory rows become the bullets of one
MEMORY.md, in the order they were saved."""

from collections.abc import Generator
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, create_engine, text

from onyx.configs.app_configs import (
    POSTGRES_DB,
    POSTGRES_HOST,
    POSTGRES_PASSWORD,
    POSTGRES_PORT,
    POSTGRES_USER,
)
from onyx.db.engine.sql_engine import SYNC_DB_API, build_connection_string
from tests.integration.common_utils.reset import downgrade_postgres, upgrade_postgres

PREVIOUS_REVISION = "a466739e2e2a"


@pytest.fixture
def engine() -> Generator[Engine, None, None]:
    upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")
    downgrade_postgres(
        database=POSTGRES_DB, config_name="alembic", revision=PREVIOUS_REVISION
    )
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


@pytest.fixture
def user_ids(engine: Engine) -> Generator[tuple[UUID, UUID], None, None]:
    ids = (uuid4(), uuid4())
    with engine.begin() as conn:
        for user_id in ids:
            conn.execute(
                text(
                    'INSERT INTO "user" (id, email, hashed_password, is_active, '
                    "is_superuser, is_verified) VALUES (:id, :email, '', true, "
                    "false, true)"
                ),
                {"id": user_id, "email": f"memory-files-{user_id.hex[:8]}@example.com"},
            )
    yield ids
    with engine.begin() as conn:
        conn.execute(
            text('DELETE FROM "user" WHERE id = ANY(:ids)'), {"ids": list(ids)}
        )


def _add_memory(engine: Engine, user_id: UUID, memory: str, created: str) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO memory (user_id, memory_text, created_at, updated_at) "
                "VALUES (:user_id, :memory, :created, :created)"
            ),
            {"user_id": user_id, "memory": memory, "created": created},
        )


def test_memory_rows_merge_into_one_memory_file_per_user(
    engine: Engine, user_ids: tuple[UUID, UUID]
) -> None:
    first, second = user_ids
    _add_memory(engine, first, "Keeps bees", "2026-03-01T10:00:00+00:00")
    _add_memory(engine, second, "Likes tea", "2026-04-02T10:00:00+00:00")
    _add_memory(engine, first, "Works on billing", "2026-01-15T10:00:00+00:00")
    _add_memory(engine, first, "Prefers short answers", "2026-05-20T12:00:00+00:00")

    upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")

    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT user_id, path, memory_text FROM memory "
                "WHERE user_id = ANY(:ids) ORDER BY id"
            ),
            {"ids": list(user_ids)},
        ).all()
    assert sorted((row.user_id, row.path, row.memory_text) for row in rows) == sorted(
        [
            (
                first,
                "MEMORY.md",
                "- Keeps bees [added: 2026-03-01]\n"
                "- Works on billing [added: 2026-01-15]\n"
                "- Prefers short answers [added: 2026-05-20]",
            ),
            (second, "MEMORY.md", "- Likes tea [added: 2026-04-02]"),
        ]
    )


def test_downgrade_splits_memory_md_back_into_rows(
    engine: Engine, user_ids: tuple[UUID, UUID]
) -> None:
    first, _ = user_ids
    _add_memory(engine, first, "Keeps bees", "2026-03-01T10:00:00+00:00")
    # A memory that spans lines keeps all its text through the round trip.
    _add_memory(engine, first, "Works on billing\nand payments", "2026-01-15")
    upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO memory (user_id, path, memory_text) "
                "VALUES (:user_id, 'projects/onyx.md', '- Ships Fridays')"
            ),
            {"user_id": first},
        )

    downgrade_postgres(
        database=POSTGRES_DB, config_name="alembic", revision=PREVIOUS_REVISION
    )

    with engine.connect() as conn:
        memories = conn.execute(
            text("SELECT memory_text FROM memory WHERE user_id = :id ORDER BY id"),
            {"id": first},
        ).scalars()
        assert list(memories) == ["Keeps bees", "Works on billing and payments"]
