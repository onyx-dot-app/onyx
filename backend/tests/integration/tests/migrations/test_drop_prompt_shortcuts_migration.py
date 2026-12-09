"""e0516b0901fc drops prompt shortcuts and keeps the no-auth trigger working."""

import importlib.util
from collections.abc import Generator
from pathlib import Path
from types import ModuleType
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

REVISION = "e0516b0901fc"
PREVIOUS_REVISION = "ed3195b6435c"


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


def _no_auth_revision() -> ModuleType:
    """f7ca3e2f45d9, which installs the trigger that the first user to
    register on a deployment that ran without auth sets off."""
    path = (
        Path(__file__).parents[4]
        / "alembic/versions/f7ca3e2f45d9_migrate_no_auth_data_to_placeholder.py"
    )
    spec = importlib.util.spec_from_file_location("no_auth_revision", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_first_signup_after_no_auth_works_without_prompt_shortcuts(
    engine: Engine,
) -> None:
    revision = _no_auth_revision()
    placeholder = UUID(revision.NO_AUTH_PLACEHOLDER_USER_UUID)
    signup = uuid4()
    with engine.begin() as conn:
        if conn.execute(
            text("SELECT count(*) FROM pg_proc WHERE proname = :name"),
            {"name": revision.FUNCTION_NAME},
        ).scalar_one():
            pytest.skip("This database already has the no-auth trigger.")
        conn.execute(
            text(
                'INSERT INTO "user" (id, email, hashed_password, is_active, '
                "is_superuser, is_verified) VALUES (:id, :email, '', true, false, true)"
            ),
            {"id": placeholder, "email": revision.NO_AUTH_PLACEHOLDER_USER_EMAIL},
        )
        conn.execute(
            text(
                "INSERT INTO inputprompt (prompt, content, active, is_public, user_id) "
                "VALUES ('Triage', 'Sort the bugs.', true, false, :user_id)"
            ),
            {"user_id": placeholder},
        )
        conn.execute(text(revision.MIGRATE_NO_AUTH_TRIGGER_FUNCTION))
        conn.execute(text(revision.MIGRATE_NO_AUTH_TRIGGER))
    try:
        upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision=REVISION)
        # A rollback and a second upgrade before anyone registers.
        downgrade_postgres(
            database=POSTGRES_DB, config_name="alembic", revision=PREVIOUS_REVISION
        )
        upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision=REVISION)
        with engine.connect() as conn:
            assert (
                conn.execute(text("SELECT to_regclass('inputprompt')")).scalar() is None
            )
            assert (
                conn.execute(
                    text(
                        "SELECT count(*) FROM information_schema.columns WHERE "
                        "table_name = 'user_preferences' "
                        "AND column_name = 'shortcut_enabled'"
                    )
                ).scalar_one()
                == 0
            )
        with engine.begin() as conn:
            conn.execute(
                text(
                    'INSERT INTO "user" (id, email, hashed_password, is_active, '
                    "is_superuser, is_verified) "
                    "VALUES (:id, :email, '', true, false, true)"
                ),
                {"id": signup, "email": f"first-{signup.hex[:8]}@example.com"},
            )
        with engine.connect() as conn:
            assert (
                conn.execute(
                    text('SELECT count(*) FROM "user" WHERE id = :id'),
                    {"id": placeholder},
                ).scalar_one()
                == 0
            )
    finally:
        with engine.begin() as conn:
            conn.execute(
                text(f'DROP TRIGGER IF EXISTS {revision.TRIGGER_NAME} ON "user"')
            )
            conn.execute(text(f"DROP FUNCTION IF EXISTS {revision.FUNCTION_NAME}()"))
            for owner in (signup, placeholder):
                conn.execute(text('DELETE FROM "user" WHERE id = :id'), {"id": owner})
