"""Migration d50e6cd658ac deletes the stored Craft sandbox tokens and the
Craft approval request and feature announcement notifications. Other tokens
and notifications stay."""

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

PREVIOUS_REVISION = "5b34675f100f"
REVISION = "d50e6cd658ac"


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


def test_craft_tokens_and_craft_notifications_deleted(engine: Engine) -> None:
    user_id = uuid4()
    with engine.begin() as conn:
        conn.execute(
            text(
                'INSERT INTO "user" (id, email, hashed_password, is_active, '
                "is_superuser, is_verified) VALUES (:id, :email, '', true, false, true)"
            ),
            {"id": user_id, "email": f"retire-craft-{user_id.hex[:8]}@example.com"},
        )
        for name, pat_type in (
            ("craft-open", "CRAFT"),
            ("user-open", "USER"),
        ):
            conn.execute(
                text(
                    "INSERT INTO personal_access_token (name, hashed_token, "
                    "token_display, user_id, pat_type) VALUES "
                    "(:name, :hashed, 'onyx_pat_...', :user_id, :pat_type)"
                ),
                {
                    "name": name,
                    "hashed": uuid4().hex + uuid4().hex,
                    "user_id": user_id,
                    "pat_type": pat_type,
                },
            )
        for notif_type, data in (
            ("APPROVAL_REQUESTED", '{"approval_id": "a"}'),
            ("FEATURE_ANNOUNCEMENT", '{"feature": "build_mode"}'),
            ("FEATURE_ANNOUNCEMENT", '{"feature": "other"}'),
            ("FEATURE_ANNOUNCEMENT", None),
            ("RELEASE_NOTES", '{"version": "v1"}'),
        ):
            conn.execute(
                text(
                    "INSERT INTO notification (notif_type, user_id, dismissed, "
                    "last_shown, first_shown, title, additional_data) VALUES "
                    "(:notif_type, :user_id, false, NOW(), NOW(), 't', "
                    "CAST(:data AS jsonb))"
                ),
                {"notif_type": notif_type, "user_id": user_id, "data": data},
            )

    upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision=REVISION)

    with engine.connect() as conn:
        tokens = (
            conn.execute(
                text("SELECT name FROM personal_access_token WHERE user_id = :user_id"),
                {"user_id": user_id},
            )
            .scalars()
            .all()
        )
        notifications = sorted(
            (row.notif_type, str(row.additional_data))
            for row in conn.execute(
                text(
                    "SELECT notif_type, additional_data FROM notification "
                    "WHERE user_id = :user_id"
                ),
                {"user_id": user_id},
            )
        )

    assert tokens == ["user-open"]
    assert notifications == [
        ("FEATURE_ANNOUNCEMENT", "None"),
        ("FEATURE_ANNOUNCEMENT", "{'feature': 'other'}"),
        ("RELEASE_NOTES", "{'version': 'v1'}"),
    ]
