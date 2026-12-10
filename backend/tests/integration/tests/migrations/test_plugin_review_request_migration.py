"""Tests for migration ed3195b6435c, which moves plugin.pending_version_id into
plugin_review_request and drops the column."""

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

PREVIOUS_REVISION = "a3c5e7f9b1d2"
REVISION = "ed3195b6435c"
_REPOSITORY = "acme/review"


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
        )
    )
    try:
        yield engine
    finally:
        upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")
        with engine.begin() as conn:
            conn.execute(
                text(
                    "DELETE FROM plugin WHERE marketplace_id IN (SELECT id FROM "
                    "plugin_marketplace WHERE repository LIKE :prefix)"
                ),
                {"prefix": f"{_REPOSITORY}-%"},
            )
            conn.execute(
                text("DELETE FROM plugin_marketplace WHERE repository LIKE :prefix"),
                {"prefix": f"{_REPOSITORY}-%"},
            )
        engine.dispose()


def _seed_plugin(engine: Engine, pending: bool) -> tuple[UUID, UUID]:
    """A published plugin with versions 1 and 2. Version 2 is pending when
    ``pending``. Returns the plugin and version 2."""
    marketplace_id, plugin_id, first_id, second_id = uuid4(), uuid4(), uuid4(), uuid4()
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO plugin_marketplace (id, kind, name, repository) "
                "VALUES (:id, 'github', :repository, :repository)"
            ),
            {"id": marketplace_id, "repository": f"{_REPOSITORY}-{plugin_id}"},
        )
        conn.execute(
            text(
                "INSERT INTO plugin (id, name, description, marketplace_id, "
                "current_version_id, published_version_id, pending_version_id) "
                "VALUES (:id, :name, '', :marketplace_id, :second, :first, "
                ":pending)"
            ),
            {
                "id": plugin_id,
                "name": f"review-{plugin_id.hex[:8]}",
                "marketplace_id": marketplace_id,
                "first": first_id,
                "second": second_id,
                "pending": second_id if pending else None,
            },
        )
        conn.execute(
            text(
                "INSERT INTO plugin_version (id, plugin_id, version_number) "
                "VALUES (:first, :plugin_id, 1), (:second, :plugin_id, 2)"
            ),
            {"first": first_id, "second": second_id, "plugin_id": plugin_id},
        )
    return plugin_id, second_id


def test_pending_versions_move_to_review_requests_and_back(engine: Engine) -> None:
    downgrade_postgres(
        database=POSTGRES_DB, config_name="alembic", revision=PREVIOUS_REVISION
    )
    pending_plugin, pending_version = _seed_plugin(engine, pending=True)
    idle_plugin, _ = _seed_plugin(engine, pending=False)

    upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision=REVISION)
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT plugin_id, version_id, status FROM plugin_review_request "
                "WHERE plugin_id = ANY(:ids)"
            ),
            {"ids": [pending_plugin, idle_plugin]},
        ).all()
    assert [tuple(row) for row in rows] == [
        (pending_plugin, pending_version, "PENDING")
    ]
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO notification (notif_type, dismissed, last_shown, "
                "first_shown, title, additional_data) VALUES "
                "('SKILL_REVIEW_DENIED', false, now(), now(), 'Denied', :data)"
            ),
            {"data": f'{{"review_request_id": "{pending_plugin}"}}'},
        )

    downgrade_postgres(
        database=POSTGRES_DB, config_name="alembic", revision=PREVIOUS_REVISION
    )
    with engine.connect() as conn:
        restored = set(
            conn.execute(
                text("SELECT id, pending_version_id FROM plugin WHERE id = ANY(:ids)"),
                {"ids": [pending_plugin, idle_plugin]},
            ).tuples()
        )
        denials = conn.execute(
            text(
                "SELECT count(*) FROM notification "
                "WHERE notif_type = 'SKILL_REVIEW_DENIED'"
            )
        ).scalar_one()
    assert restored == {(pending_plugin, pending_version), (idle_plugin, None)}
    assert denials == 0
