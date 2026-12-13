"""Migration 5d1e8c3a9f72 moves the agent action settings to rows by id."""

from functools import partial

import pytest
from alembic.config import Config as AlembicConfig
from pytest_alembic.config import Config
from pytest_alembic.runner import MigrationContext
from sqlalchemy import text
from sqlalchemy.engine import Engine

from tests.integration.tests.migrations.ddl_baseline import exclude_known_drift

PREVIOUS = "5c1e7a9b3d20"


@pytest.fixture
def alembic_config() -> Config:
    return Config(
        config_options={
            "process_revision_directives": partial(exclude_known_drift, chain="alembic")
        },
        alembic_config=AlembicConfig("alembic.ini", ini_section="alembic"),
    )


@pytest.mark.alembic
def test_a_link_that_the_code_refused_stays_blocked(
    alembic_runner: MigrationContext, alembic_engine: Engine
) -> None:
    """A link whose settings the code refused blocked each of its actions:
    the upgrade blocks it. An explicit null default is such a setting."""
    alembic_runner.migrate_up_to(PREVIOUS)
    links = {
        9001: '{"default": "ask", "actions": {"hello": "blocked"}}',
        9002: '{"default": null}',
        9003: '{"actions": {"hello": null}}',
        9004: "{}",
    }
    with alembic_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO persona (id, name, deleted, description, is_listed, "
                "is_public, builtin_persona) "
                "VALUES (9000, 'agent', false, '', true, true, false)"
            )
        )
        for integration_id, settings in links.items():
            connection.execute(
                text("INSERT INTO tool (id, name, enabled) VALUES (:id, :name, true)"),
                {"id": integration_id, "name": f"tool_{integration_id}"},
            )
            connection.execute(
                text(
                    "INSERT INTO integration (id, kind, name, auth_mode, tool_id) "
                    "VALUES (:id, 'api', :name, 'none', :id)"
                ),
                {"id": integration_id, "name": f"integration_{integration_id}"},
            )
            connection.execute(
                text(
                    "INSERT INTO integration_action "
                    "(integration_id, key, source, display_name) "
                    "VALUES (:id, 'hello', 'external_app', 'hello')"
                ),
                {"id": integration_id},
            )
            connection.execute(
                text(
                    "INSERT INTO persona__integration "
                    "(persona_id, integration_id, action_settings) "
                    "VALUES (9000, :id, CAST(:settings AS jsonb))"
                ),
                {"id": integration_id, "settings": settings},
            )

    alembic_runner.migrate_up_one()

    with alembic_engine.connect() as connection:
        defaults = dict(
            connection.execute(
                text(
                    "SELECT integration_id, default_policy FROM persona__integration "
                    "WHERE persona_id = 9000"
                )
            )
            .tuples()
            .all()
        )
        actions = (
            connection.execute(
                text(
                    "SELECT s.integration_id, s.policy "
                    "FROM persona__integration_action s WHERE s.persona_id = 9000"
                )
            )
            .tuples()
            .all()
        )
    assert defaults == {
        9001: "ask",
        9002: "blocked",
        9003: "blocked",
        9004: "inherit",
    }
    assert actions == [(9001, "blocked")]
