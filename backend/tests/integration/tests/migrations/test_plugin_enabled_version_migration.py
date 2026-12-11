"""Migration c9304887effc sets enabled_version_id to the plugin's current
version for each preference that is on."""

from uuid import uuid4

from sqlalchemy import Engine, text

from tests.integration.common_utils.reset import upgrade_postgres


def test_enabled_preferences_get_the_current_version_in_one_upgrade(
    alembic_engine: Engine,
) -> None:
    database = alembic_engine.url.database
    assert database is not None
    upgrade_postgres(database=database, revision="a3c51e9d27f4")
    plugin, first, current, on_user, off_user = (uuid4() for _ in range(5))
    with alembic_engine.begin() as conn:
        # One statement per user: the self-dropping trigger of revision
        # f7ca3e2f45d9 fails on the second row of a multi-row insert.
        conn.execute(
            text(
                'INSERT INTO "user" (id, email, hashed_password, is_active, '
                "is_superuser, is_verified) VALUES (:id, :email, '', true, false, true)"
            ),
            [{"id": u, "email": f"{u}@example.com"} for u in (on_user, off_user)],
        )
        conn.execute(
            text(
                "INSERT INTO plugin (id, name, description, marketplace_id, "
                "author_user_id, current_version_id) SELECT :plugin, 'kit', '', id, "
                ":off, :current FROM plugin_marketplace "
                "WHERE kind = 'organization_library'"
            ),
            {"plugin": plugin, "off": off_user, "current": current},
        )
        conn.execute(
            text(
                "INSERT INTO plugin_version (id, plugin_id, version_number) "
                "VALUES (:first, :plugin, 1), (:current, :plugin, 2)"
            ),
            {"first": first, "current": current, "plugin": plugin},
        )
        conn.execute(
            text(
                "INSERT INTO user_plugin_preference (user_id, plugin_id, enabled) "
                "VALUES (:on, :plugin, true), (:off, :plugin, false)"
            ),
            {"on": on_user, "off": off_user, "plugin": plugin},
        )

    upgrade_postgres(database=database, revision="head")

    with alembic_engine.connect() as conn:
        rows = conn.execute(
            text("SELECT user_id, enabled_version_id FROM user_plugin_preference")
        )
        assert dict(rows.tuples().all()) == {on_user: current, off_user: None}
