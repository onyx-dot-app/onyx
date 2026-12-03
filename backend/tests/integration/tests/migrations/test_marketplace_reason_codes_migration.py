"""A sync result saved before 74d11eb22d holds reason codes that no longer
exist, so the marketplace page and its next sync could not read it."""

import json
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
from onyx.skills.marketplace.models import MarketplaceEntryResult
from tests.integration.common_utils.reset import downgrade_postgres, upgrade_postgres

PREVIOUS_REVISION = "9d1eec8a2af8"

LIMIT_REASON = "The plugin reads more repositories than the limit."
OLD_RESULT = [
    {
        "key": "plugin:a",
        "path": "plugins/a",
        "status": "blocked",
        "reason": LIMIT_REASON,
        "reason_code": "external_repository_limit",
    },
    {"key": "plugin:b", "path": "plugins/b", "status": "ok"},
    {
        "key": "plugin:c",
        "path": None,
        "status": "blocked",
        "reason": LIMIT_REASON,
        "reason_code": "external_repository_limit_without_login",
    },
    {
        "key": "plugin:d",
        "path": "plugins/d",
        "status": "not_supported",
        "reason": "Onyx runs only skills and MCP servers.",
        "reason_code": "skills_and_mcp_only",
    },
]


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
def marketplace_id(engine: Engine) -> Generator[UUID, None, None]:
    marketplace_id = uuid4()
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO plugin_marketplace (id, kind, name, repository, "
                "last_sync_result) VALUES (:id, 'github', 'acme/tools', "
                "'acme/tools', CAST(:result AS jsonb))"
            ),
            {"id": marketplace_id, "result": json.dumps(OLD_RESULT)},
        )
    yield marketplace_id
    with engine.begin() as conn:
        conn.execute(
            text("DELETE FROM plugin_marketplace WHERE id = :id"),
            {"id": marketplace_id},
        )


def test_upgrade_drops_removed_reason_codes(
    engine: Engine, marketplace_id: UUID
) -> None:
    upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")

    with engine.connect() as conn:
        stored = conn.execute(
            text("SELECT last_sync_result FROM plugin_marketplace WHERE id = :id"),
            {"id": marketplace_id},
        ).scalar_one()

    assert [entry["key"] for entry in stored] == [
        "plugin:a",
        "plugin:b",
        "plugin:c",
        "plugin:d",
    ]
    assert [entry.get("reason_code") for entry in stored] == [
        None,
        None,
        None,
        "skills_and_mcp_only",
    ]
    assert stored[0]["reason"] == LIMIT_REASON
    assert stored[1] == OLD_RESULT[1]
    # The page and the next sync read the result with this model.
    for entry in stored:
        MarketplaceEntryResult.model_validate(entry)
