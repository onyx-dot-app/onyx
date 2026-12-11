"""Migration a7c4e2f9b1d3 deletes the preset and URL-pattern apps with each row
that belongs to them, keeps the other integrations, and records the removal
on each task that used one."""

import json
from collections.abc import Generator
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Connection, Engine, create_engine, inspect, text

from onyx.configs.app_configs import (
    POSTGRES_DB,
    POSTGRES_HOST,
    POSTGRES_PASSWORD,
    POSTGRES_PORT,
    POSTGRES_USER,
)
from onyx.db.engine.sql_engine import SYNC_DB_API, build_connection_string
from onyx.utils.encryption import encrypt_string_to_bytes
from tests.integration.common_utils.reset import downgrade_postgres, upgrade_postgres

PREVIOUS_REVISION = "5c1e7a9b3d20"
REVISION = "a7c4e2f9b1d3"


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


def _secret(value: dict[str, str]) -> bytes:
    return encrypt_string_to_bytes(json.dumps(value))


def _external_app_integration(
    conn: Connection, user_id: UUID, persona_id: int, task_id: UUID, app_type: str
) -> int:
    """An app with a connection, an OAuth client, an action, a policy, a grant,
    a choice, an agent link and a task link."""
    app_id = conn.execute(
        text(
            "INSERT INTO external_app (app_type, name, upstream_url_patterns, "
            "auth_template, organization_credentials) VALUES (:type, :name, "
            "ARRAY['https://api.example.com/*'], '{}', :creds) RETURNING id"
        ),
        {"type": app_type, "name": f"app-{app_type}", "creds": _secret({})},
    ).scalar_one()
    integration_id = conn.execute(
        text(
            "INSERT INTO integration (kind, name, owner_user_id, "
            "installation_policy, auth_mode, auth_method, external_app_id) "
            "VALUES ('api', :name, :user_id, 'AVAILABLE', 'individual', "
            "'oauth2', :app_id) RETURNING id"
        ),
        {"name": f"app-{app_type}", "user_id": user_id, "app_id": app_id},
    ).scalar_one()
    for statement in (
        "INSERT INTO integration_oauth_client (integration_id, provider_mode) "
        "VALUES (:id, 'preset')",
        "INSERT INTO integration_action (integration_id, key, source, display_name, "
        "default_policy) VALUES (:id, 'unspecified', 'external_app', 'Any', 'ask')",
        "INSERT INTO integration_action_policy (integration_id, action, user_id, "
        "policy) VALUES (:id, 'unspecified', NULL, 'allow')",
        "INSERT INTO integration__user (integration_id, user_id) VALUES (:id, :user)",
        "INSERT INTO user_integration_preference (user_id, integration_id, enabled) "
        "VALUES (:user, :id, true)",
        "INSERT INTO persona__integration (persona_id, integration_id) "
        "VALUES (:persona, :id)",
        "INSERT INTO scheduled_task__integration (scheduled_task_id, integration_id) "
        "VALUES (:task, :id)",
        "INSERT INTO gated_app (external_app_id) VALUES (:app)",
    ):
        conn.execute(
            text(statement),
            {
                "id": integration_id,
                "user": user_id,
                "persona": persona_id,
                "task": task_id,
                "app": app_id,
            },
        )
    conn.execute(
        text(
            "INSERT INTO integration_connection (integration_id, user_id, secret) "
            "VALUES (:id, :user, :secret)"
        ),
        {"id": integration_id, "user": user_id, "secret": _secret({"a": "b"})},
    )
    return integration_id


def test_the_upgrade_deletes_preset_and_url_pattern_apps_and_keeps_the_rest(
    engine: Engine,
) -> None:
    tag = uuid4().hex[:8]
    user_id = uuid4()
    task_id = uuid4()
    with engine.begin() as conn:
        conn.execute(
            text(
                'INSERT INTO "user" (id, email, hashed_password, is_active, '
                "is_superuser, is_verified) VALUES (:id, :email, '', true, false, "
                "true)"
            ),
            {"id": user_id, "email": f"preset-apps-{tag}@example.com"},
        )
        persona_id = conn.execute(
            text(
                "INSERT INTO persona (name, user_id, deleted, description, "
                "is_listed, is_public, builtin_persona) VALUES (:name, :user_id, "
                "false, 'd', true, true, false) RETURNING id"
            ),
            {"name": f"preset-apps-{tag}", "user_id": user_id},
        ).scalar_one()
        conn.execute(
            text(
                "INSERT INTO scheduled_task (id, user_id, name, prompt, editor_mode, "
                "rrule) VALUES (:id, :user_id, 'Report', 'p', 'simple', "
                "'FREQ=DAILY')"
            ),
            {"id": task_id, "user_id": user_id},
        )
        preset = _external_app_integration(conn, user_id, persona_id, task_id, "LINEAR")
        custom = _external_app_integration(conn, user_id, persona_id, task_id, "CUSTOM")
        mcp = conn.execute(
            text(
                "INSERT INTO integration (kind, name, installation_policy, "
                "auth_mode) VALUES ('mcp', :name, 'AVAILABLE', 'none') RETURNING id"
            ),
            {"name": f"mcp-{tag}"},
        ).scalar_one()
        conn.execute(
            text(
                "INSERT INTO mcp_server (integration_id, owner, name, server_url) "
                "VALUES (:id, '', 'mcp', 'https://mcp.example.com/mcp')"
            ),
            {"id": mcp},
        )
        api_app_id = conn.execute(
            text(
                "INSERT INTO api_app (api_type, base_url, graphql_schema) VALUES "
                "('graphql', 'https://gql.example.com/graphql', "
                "'type Query { a: String }') RETURNING id"
            )
        ).scalar_one()
        graphql = conn.execute(
            text(
                "INSERT INTO integration (kind, name, installation_policy, "
                "auth_mode, api_app_id) VALUES ('api', :name, 'AVAILABLE', 'none', "
                ":app) RETURNING id"
            ),
            {"name": f"graphql-{tag}", "app": api_app_id},
        ).scalar_one()
        conn.execute(
            text(
                "INSERT INTO persona__integration (persona_id, integration_id) "
                "VALUES (:persona, :id)"
            ),
            {"persona": persona_id, "id": graphql},
        )
        conn.execute(
            text(
                "INSERT INTO skill (id, name, description, built_in_skill_id) "
                "VALUES (:id, 'linear', '', 'linear')"
            ),
            {"id": uuid4()},
        )

    upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision=REVISION)

    gone = [preset, custom]
    with engine.connect() as conn:
        remaining = set(
            conn.execute(
                text("SELECT id FROM integration WHERE id = ANY(:ids)"),
                {"ids": [preset, custom, mcp, graphql]},
            ).scalars()
        )
        assert remaining == {mcp, graphql}
        for table in (
            "integration_connection",
            "integration_oauth_client",
            "integration_action",
            "integration_action_policy",
            "integration__user",
            "user_integration_preference",
            "persona__integration",
            "scheduled_task__integration",
        ):
            assert (
                conn.execute(
                    text(
                        f"SELECT count(*) FROM {table} WHERE integration_id = ANY(:ids)"
                    ),
                    {"ids": gone},
                ).scalar_one()
                == 0
            ), table
        assert sorted(
            conn.execute(
                text(
                    "SELECT integration_name FROM scheduled_task__removed_integration "
                    "WHERE scheduled_task_id = :task"
                ),
                {"task": task_id},
            ).scalars()
        ) == ["app-CUSTOM", "app-LINEAR"]
        assert (
            conn.execute(
                text(
                    "SELECT count(*) FROM persona__integration "
                    "WHERE persona_id = :persona"
                ),
                {"persona": persona_id},
            ).scalar_one()
            == 1
        )
        assert (
            conn.execute(
                text("SELECT count(*) FROM skill WHERE built_in_skill_id = 'linear'")
            ).scalar_one()
            == 0
        )
        assert conn.execute(text("SELECT count(*) FROM gated_app")).scalar_one() == 0
        tables = set(inspect(conn).get_table_names())
        assert not tables & {
            "external_app",
            "external_app__skill",
            "external_app_user_credential",
        }
        assert "external_app_id" not in {
            column["name"] for column in inspect(conn).get_columns("integration")
        }
        conn.execute(text("DELETE FROM scheduled_task WHERE id = :id"), {"id": task_id})
        conn.execute(
            text("DELETE FROM integration WHERE id = ANY(:ids)"),
            {"ids": [mcp, graphql]},
        )
        conn.execute(text("DELETE FROM api_app WHERE id = :id"), {"id": api_app_id})
        conn.execute(text("DELETE FROM persona WHERE id = :id"), {"id": persona_id})
        conn.execute(text('DELETE FROM "user" WHERE id = :id'), {"id": user_id})
        conn.commit()


def test_the_downgrade_gives_back_the_unique_external_app_column(
    engine: Engine,
) -> None:
    with engine.connect() as conn:
        unique = (
            conn.execute(
                text(
                    "SELECT conname FROM pg_constraint "
                    "WHERE conrelid = 'integration'::regclass AND contype = 'u' "
                    "AND pg_get_constraintdef(oid) = 'UNIQUE (external_app_id)'"
                )
            )
            .scalars()
            .all()
        )
    assert unique == ["integration_external_app_id_key"]
