"""Migration d50e6cd658ac revokes the stored Craft sandbox tokens and deletes
the Craft approval request and feature announcement notifications. Other
tokens and notifications stay as they are."""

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


def test_craft_tokens_revoked_and_craft_notifications_deleted(engine: Engine) -> None:
    user_id = uuid4()
    with engine.begin() as conn:
        conn.execute(
            text(
                'INSERT INTO "user" (id, email, hashed_password, is_active, '
                "is_superuser, is_verified) VALUES (:id, :email, '', true, false, true)"
            ),
            {"id": user_id, "email": f"retire-craft-{user_id.hex[:8]}@example.com"},
        )
        # name -> (pat_type, expires_at SQL)
        for name, pat_type, expires_at in (
            ("craft-open", "CRAFT", "NULL"),
            ("craft-future", "CRAFT", "NOW() + interval '1 day'"),
            ("craft-expired", "CRAFT", "'2020-01-01T00:00:00+00:00'"),
            ("user-open", "USER", "NULL"),
        ):
            conn.execute(
                text(
                    "INSERT INTO personal_access_token (name, hashed_token, "
                    "token_display, user_id, expires_at, pat_type) VALUES "
                    f"(:name, :hashed, 'onyx_pat_...', :user_id, {expires_at}, :pat_type)"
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
        tokens = {
            row.name: (row.is_revoked, row.expired)
            for row in conn.execute(
                text(
                    "SELECT name, is_revoked, "
                    "(expires_at IS NOT NULL AND expires_at <= NOW()) AS expired "
                    "FROM personal_access_token WHERE user_id = :user_id"
                ),
                {"user_id": user_id},
            )
        }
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

    assert tokens == {
        "craft-open": (True, True),
        "craft-future": (True, True),
        # Already expired: left as it was.
        "craft-expired": (False, True),
        "user-open": (False, False),
    }
    assert notifications == [
        ("FEATURE_ANNOUNCEMENT", "None"),
        ("FEATURE_ANNOUNCEMENT", "{'feature': 'other'}"),
        ("RELEASE_NOTES", "{'version': 'v1'}"),
    ]
