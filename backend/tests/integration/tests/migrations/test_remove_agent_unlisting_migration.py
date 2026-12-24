"""Migration 6f859e35489c makes each unlisted agent private to its owners."""

from uuid import UUID, uuid4

import pytest
from alembic.config import Config as AlembicConfig
from pytest_alembic.config import Config
from pytest_alembic.runner import MigrationContext
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from onyx.db.models import User
from onyx.db.persona import user_can_access_persona

PARENT = "a6b6d3d0da83"
REVISION = "6f859e35489c"

UNLISTED_ID = 9001
LISTED_ID = 9002


@pytest.fixture
def alembic_config() -> Config:
    return Config(alembic_config=AlembicConfig("alembic.ini", ini_section="alembic"))


def _insert_user(engine: Engine, name: str) -> UUID:
    user_id = uuid4()
    with engine.begin() as conn:
        conn.execute(
            text(
                'INSERT INTO "user" (id, email, hashed_password, is_active, '
                "is_superuser, is_verified) "
                "VALUES (:id, :email, '', true, false, true)"
            ),
            {"id": user_id, "email": f"{name}-{user_id.hex[:8]}@example.com"},
        )
    return user_id


def _share_rows(engine: Engine, persona_id: int) -> tuple[int, int]:
    with engine.connect() as conn:
        users = conn.scalar(
            text("SELECT count(*) FROM persona__user WHERE persona_id = :id"),
            {"id": persona_id},
        )
        groups = conn.scalar(
            text("SELECT count(*) FROM persona__user_group WHERE persona_id = :id"),
            {"id": persona_id},
        )
    return int(users or 0), int(groups or 0)


@pytest.mark.alembic
def test_unlisted_agent_becomes_private_to_its_owner(
    alembic_runner: MigrationContext, alembic_engine: Engine
) -> None:
    alembic_runner.migrate_up_to(PARENT)
    owner = _insert_user(alembic_engine, "owner")
    sharee = _insert_user(alembic_engine, "sharee")
    group_member = _insert_user(alembic_engine, "member")
    with alembic_engine.begin() as conn:
        group_id = conn.scalar(
            text(
                "INSERT INTO user_group (name, is_up_to_date, is_up_for_deletion) "
                "VALUES ('unlist-migration', true, false) RETURNING id"
            )
        )
        conn.execute(
            text(
                "INSERT INTO user__user_group (user_group_id, user_id) "
                "VALUES (:group_id, :user_id)"
            ),
            {"group_id": group_id, "user_id": group_member},
        )
        for persona_id, is_listed in ((UNLISTED_ID, False), (LISTED_ID, True)):
            conn.execute(
                text(
                    "INSERT INTO persona (id, user_id, name, description, deleted, "
                    "is_listed, is_public, builtin_persona) "
                    "VALUES (:id, :owner, :name, '', false, :listed, true, false)"
                ),
                {
                    "id": persona_id,
                    "owner": owner,
                    "name": f"agent-{persona_id}",
                    "listed": is_listed,
                },
            )
            conn.execute(
                text(
                    "INSERT INTO persona__user (persona_id, user_id) "
                    "VALUES (:id, :user_id)"
                ),
                {"id": persona_id, "user_id": sharee},
            )
            conn.execute(
                text(
                    "INSERT INTO persona__user_group (persona_id, user_group_id, "
                    "installation_policy) VALUES (:id, :group_id, 'REQUIRED')"
                ),
                {"id": persona_id, "group_id": group_id},
            )

    alembic_runner.migrate_up_to(REVISION)

    with alembic_engine.connect() as conn:
        public = set(
            conn.execute(
                text("SELECT id, is_public FROM persona WHERE id IN (:a, :b)"),
                {"a": UNLISTED_ID, "b": LISTED_ID},
            ).tuples()
        )
    assert public == {(UNLISTED_ID, False), (LISTED_ID, True)}
    assert _share_rows(alembic_engine, UNLISTED_ID) == (0, 0)
    assert _share_rows(alembic_engine, LISTED_ID) == (1, 1)

    with Session(alembic_engine) as db:

        def can_use(user_id: UUID, persona_id: int) -> bool:
            return user_can_access_persona(db, persona_id, db.get_one(User, user_id))

        assert can_use(owner, UNLISTED_ID)
        assert not can_use(sharee, UNLISTED_ID)
        assert not can_use(group_member, UNLISTED_ID)
        assert can_use(sharee, LISTED_ID)
        assert can_use(group_member, LISTED_ID)
