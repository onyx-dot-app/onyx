"""Migration 2ed1f79bbf86: each pin becomes an added agent, the pin stays,
and a featured agent becomes On by default."""

from uuid import uuid4

import pytest
from alembic.config import Config as AlembicConfig
from pytest_alembic.config import Config
from pytest_alembic.runner import MigrationContext
from sqlalchemy import text
from sqlalchemy.engine import Engine

BEFORE = "129539374fe2"
REVISION = "2ed1f79bbf86"


@pytest.fixture
def alembic_config() -> Config:
    return Config(alembic_config=AlembicConfig("alembic.ini", ini_section="alembic"))


@pytest.mark.alembic
def test_pins_stay_added_and_pinned(
    alembic_runner: MigrationContext, alembic_engine: Engine
) -> None:
    alembic_runner.migrate_up_to(BEFORE)
    user_id = uuid4()
    with alembic_engine.begin() as connection:
        connection.execute(
            text(
                'INSERT INTO "user" (id, email, hashed_password, is_active, '
                "is_superuser, is_verified) "
                "VALUES (:id, :email, '', true, false, true)"
            ),
            {"id": user_id, "email": f"{user_id}@example.com"},
        )
        featured, plain = (
            connection.execute(
                text(
                    "INSERT INTO persona (name, description, builtin_persona, "
                    "deleted, is_listed, is_public, is_featured) "
                    "VALUES (:name, '', false, false, true, true, :featured) "
                    "RETURNING id"
                ),
                {"name": f"agent-{uuid4()}", "featured": is_featured},
            ).scalar_one()
            for is_featured in (True, False)
        )
        connection.execute(
            text(
                "INSERT INTO user__pinned_persona (user_id, persona_id, "
                "display_order) VALUES (:user_id, :persona_id, 0)"
            ),
            {"user_id": user_id, "persona_id": plain},
        )

    alembic_runner.migrate_up_to(REVISION)

    with alembic_engine.connect() as connection:
        preferences = connection.execute(
            text(
                "SELECT persona_id, enabled FROM user_persona_preference "
                "WHERE user_id = :user_id"
            ),
            {"user_id": user_id},
        ).all()
        pins = connection.execute(
            text(
                "SELECT persona_id FROM user__pinned_persona WHERE user_id = :user_id"
            ),
            {"user_id": user_id},
        ).all()
        policies = {
            row.id: row.installation_policy
            for row in connection.execute(
                text(
                    "SELECT id, installation_policy FROM persona "
                    "WHERE id IN (:featured, :plain)"
                ),
                {"featured": featured, "plain": plain},
            )
        }

    assert [tuple(row) for row in preferences] == [(plain, True)]
    assert [tuple(row) for row in pins] == [(plain,)]
    assert policies == {featured: "DEFAULT", plain: "AVAILABLE"}
