"""Migration dc7260857abe grants create:integrations and create:plugins to the
Basic group. An admin can grant them to any group, so the downgrade removes
them from each group and each user."""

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

PREVIOUS_REVISION = "a7c4e2f9b1d3"
REVISION = "dc7260857abe"
TOKENS = ["create:integrations", "create:plugins"]


@pytest.fixture
def engine() -> Generator[Engine, None, None]:
    upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")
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


def test_downgrade_removes_the_tokens_everywhere(engine: Engine) -> None:
    suffix = uuid4().hex[:8]
    user_id = uuid4()
    with engine.begin() as conn:
        group_id = conn.execute(
            text(
                "INSERT INTO user_group (name, is_up_to_date, is_up_for_deletion) "
                "VALUES (:name, true, false) RETURNING id"
            ),
            {"name": f"creators-{suffix}"},
        ).scalar_one()
        for permission, deleted in zip(TOKENS, [False, True], strict=True):
            conn.execute(
                text(
                    "INSERT INTO permission_grant "
                    "(group_id, permission, grant_source, is_deleted) "
                    "VALUES (:group_id, :permission, 'USER', :deleted)"
                ),
                {"group_id": group_id, "permission": permission, "deleted": deleted},
            )
        conn.execute(
            text(
                'INSERT INTO "user" (id, email, hashed_password, is_active, '
                "is_superuser, is_verified, effective_permissions) VALUES "
                "(:id, :email, '', true, false, true, CAST(:perms AS jsonb))"
            ),
            {
                "id": user_id,
                "email": f"creator-{suffix}@example.com",
                "perms": '["basic", "create:integrations", "create:plugins"]',
            },
        )
    try:
        downgrade_postgres(
            database=POSTGRES_DB, config_name="alembic", revision=PREVIOUS_REVISION
        )
        with engine.connect() as conn:
            left = conn.execute(
                text(
                    "SELECT count(*) FROM permission_grant WHERE permission = ANY(:t)"
                ),
                {"t": TOKENS},
            ).scalar_one()
            permissions = conn.execute(
                text('SELECT effective_permissions FROM "user" WHERE id = :id'),
                {"id": user_id},
            ).scalar_one()
        assert left == 0
        assert permissions == ["basic"]
    finally:
        with engine.begin() as conn:
            conn.execute(text('DELETE FROM "user" WHERE id = :id'), {"id": user_id})
            conn.execute(
                text("DELETE FROM user_group WHERE id = :id"), {"id": group_id}
            )


def test_upgrade_gives_basic_members_the_tokens(engine: Engine) -> None:
    downgrade_postgres(
        database=POSTGRES_DB, config_name="alembic", revision=PREVIOUS_REVISION
    )
    user_id = uuid4()
    with engine.begin() as conn:
        conn.execute(
            text(
                'INSERT INTO "user" (id, email, hashed_password, is_active, '
                "is_superuser, is_verified, effective_permissions) VALUES "
                "(:id, :email, '', true, false, true, CAST(:perms AS jsonb))"
            ),
            {
                "id": user_id,
                "email": f"member-{user_id.hex[:8]}@example.com",
                "perms": '["basic"]',
            },
        )
        conn.execute(
            text(
                "INSERT INTO user__user_group (user_group_id, user_id) SELECT id, :id "
                "FROM user_group WHERE name = 'Basic' AND is_default"
            ),
            {"id": user_id},
        )
    try:
        upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")
        with engine.connect() as conn:
            permissions = conn.execute(
                text('SELECT effective_permissions FROM "user" WHERE id = :id'),
                {"id": user_id},
            ).scalar_one()
            granted = conn.execute(
                text(
                    "SELECT permission FROM permission_grant g JOIN user_group u "
                    "ON u.id = g.group_id WHERE u.name = 'Basic' AND u.is_default "
                    "AND NOT g.is_deleted AND g.permission = ANY(:t)"
                ),
                {"t": TOKENS},
            ).scalars()
            assert sorted(granted) == TOKENS
        assert sorted(permissions) == ["basic", *TOKENS]
    finally:
        with engine.begin() as conn:
            conn.execute(
                text("DELETE FROM user__user_group WHERE user_id = :id"),
                {"id": user_id},
            )
            conn.execute(text('DELETE FROM "user" WHERE id = :id'), {"id": user_id})
