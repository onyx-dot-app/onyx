"""Migration c9304887effc sets user_plugin_preference.enabled_version_id to the
plugin's current version for each preference that is on, so the hooks that
run before the deploy keep running after it."""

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

PREVIOUS_REVISION = "a3c51e9d27f4"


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
def seeded(
    engine: Engine,
) -> Generator[tuple[UUID, UUID, UUID, UUID], None, None]:
    """A plugin at version 2, and two users: one who has it on and one who
    has it off. Returns the plugin, version 2 and the two users."""
    marketplace_id, plugin_id, first_id, current_id = (uuid4() for _ in range(4))
    on_user, off_user = uuid4(), uuid4()
    with engine.begin() as conn:
        conn.execute(
            text(
                'INSERT INTO "user" (id, email, hashed_password, is_active, '
                "is_superuser, is_verified) VALUES "
                "(:on, :on_email, '', true, false, true), "
                "(:off, :off_email, '', true, false, true)"
            ),
            {
                "on": on_user,
                "off": off_user,
                "on_email": f"on-{on_user}@example.com",
                "off_email": f"off-{off_user}@example.com",
            },
        )
        conn.execute(
            text(
                "INSERT INTO plugin_marketplace (id, kind, name, repository) "
                "VALUES (:id, 'github', :repository, :repository)"
            ),
            {"id": marketplace_id, "repository": f"acme/hooks-{plugin_id}"},
        )
        conn.execute(
            text(
                "INSERT INTO plugin (id, name, description, marketplace_id, "
                "author_user_id, current_version_id) VALUES (:id, :name, '', "
                ":marketplace_id, :author, :current)"
            ),
            {
                "id": plugin_id,
                "name": f"hooks-{plugin_id.hex[:8]}",
                "marketplace_id": marketplace_id,
                "author": off_user,
                "current": current_id,
            },
        )
        conn.execute(
            text(
                "INSERT INTO plugin_version (id, plugin_id, version_number) "
                "VALUES (:first, :plugin_id, 1), (:current, :plugin_id, 2)"
            ),
            {"first": first_id, "current": current_id, "plugin_id": plugin_id},
        )
        conn.execute(
            text(
                "INSERT INTO user_plugin_preference (user_id, plugin_id, enabled) "
                "VALUES (:on, :plugin_id, true), (:off, :plugin_id, false)"
            ),
            {"on": on_user, "off": off_user, "plugin_id": plugin_id},
        )
    yield plugin_id, current_id, on_user, off_user
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM plugin WHERE id = :id"), {"id": plugin_id})
        conn.execute(
            text("DELETE FROM plugin_marketplace WHERE id = :id"),
            {"id": marketplace_id},
        )
        conn.execute(
            text('DELETE FROM "user" WHERE id = ANY(:ids)'),
            {"ids": [on_user, off_user]},
        )


def test_enabled_preferences_get_the_current_version_in_one_upgrade(
    engine: Engine, seeded: tuple[UUID, UUID, UUID, UUID]
) -> None:
    plugin_id, current_id, on_user, off_user = seeded

    upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")

    with engine.connect() as conn:
        rows = dict(
            conn.execute(
                text(
                    "SELECT user_id, enabled_version_id FROM user_plugin_preference "
                    "WHERE plugin_id = :plugin_id"
                ),
                {"plugin_id": plugin_id},
            )
            .tuples()
            .all()
        )
    assert rows == {on_user: current_id, off_user: None}
