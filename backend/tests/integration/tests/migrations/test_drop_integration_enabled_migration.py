"""Migration 6ab506e3279f drops integration.enabled. An integration that an
admin turned off gets the company setting NOT_AVAILABLE first, and keeps its
shares and the choices of its users."""

from collections.abc import Generator
from uuid import uuid4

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

PREVIOUS_REVISION = "091ae50c8c04"
POLICIES = ("NOT_AVAILABLE", "AVAILABLE", "DEFAULT", "REQUIRED")
API_APP_URL = "https://drop-enabled.example.com"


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
        with engine.begin() as conn:
            conn.execute(
                text("DELETE FROM integration WHERE name LIKE 'drop-enabled-%'")
            )
            conn.execute(
                text("DELETE FROM api_app WHERE base_url = :url"), {"url": API_APP_URL}
            )
            conn.execute(text("DELETE FROM \"user\" WHERE email LIKE 'drop-enabled-%'"))
        upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")
        engine.dispose()


def test_upgrade_makes_a_turned_off_integration_not_available(engine: Engine) -> None:
    user_id = uuid4()
    ids: dict[tuple[str, bool], int] = {}
    with engine.begin() as conn:
        conn.execute(
            text(
                'INSERT INTO "user" (id, email, hashed_password, is_active, '
                "is_superuser, is_verified, role) VALUES "
                "(:id, :email, 'x', true, false, true, 'BASIC')"
            ),
            {"id": user_id, "email": f"drop-enabled-{user_id}@example.com"},
        )
        for policy in POLICIES:
            for enabled in (True, False):
                api_app_id = conn.execute(
                    text(
                        "INSERT INTO api_app (api_type, base_url, openapi_document) "
                        "VALUES ('rest', :base_url, '{}') RETURNING id"
                    ),
                    {"base_url": API_APP_URL},
                ).scalar_one()
                ids[policy, enabled] = conn.execute(
                    text(
                        "INSERT INTO integration (name, kind, auth_mode, "
                        "installation_policy, enabled, api_app_id) VALUES "
                        "(:name, 'api', 'none', :policy, :enabled, :api_app_id) "
                        "RETURNING id"
                    ),
                    {
                        "name": f"drop-enabled-{uuid4().hex[:8]}",
                        "policy": policy,
                        "enabled": enabled,
                        "api_app_id": api_app_id,
                    },
                ).scalar_one()
        off = ids["REQUIRED", False]
        conn.execute(
            text(
                "INSERT INTO integration__user (integration_id, user_id) "
                "VALUES (:integration_id, :user_id)"
            ),
            {"integration_id": off, "user_id": user_id},
        )
        conn.execute(
            text(
                "INSERT INTO user_integration_preference "
                "(user_id, integration_id, enabled) "
                "VALUES (:user_id, :integration_id, true)"
            ),
            {"integration_id": off, "user_id": user_id},
        )

    upgrade_postgres(
        database=POSTGRES_DB, config_name="alembic", revision="6ab506e3279f"
    )

    with engine.connect() as conn:
        after = dict(
            conn.execute(
                text(
                    "SELECT id, installation_policy FROM integration "
                    "WHERE id = ANY(:ids)"
                ),
                {"ids": list(ids.values())},
            )
            .tuples()
            .all()
        )
        shares = conn.execute(
            text("SELECT count(*) FROM integration__user WHERE integration_id = :id"),
            {"id": off},
        ).scalar_one()
        choices = (
            conn.execute(
                text(
                    "SELECT enabled FROM user_integration_preference "
                    "WHERE integration_id = :id"
                ),
                {"id": off},
            )
            .scalars()
            .all()
        )
        has_column = conn.execute(
            text(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_schema = current_schema() "
                "AND table_name = 'integration' AND column_name = 'enabled'"
            )
        ).scalar_one()

    assert after == {
        ids[policy, enabled]: policy if enabled else "NOT_AVAILABLE"
        for policy, enabled in ids
    }
    assert shares == 1
    assert choices == [True]
    assert has_column == 0
