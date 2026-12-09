"""e0516b0901fc moves each user's prompt shortcuts to personal skills and
drops the public ones."""

import hashlib
import importlib.util
from collections.abc import Generator
from pathlib import Path
from types import ModuleType
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Connection, Engine, create_engine, text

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


@pytest.fixture
def user_id(engine: Engine) -> Generator[UUID, None, None]:
    user_id = uuid4()
    with engine.begin() as conn:
        conn.execute(
            text(
                'INSERT INTO "user" (id, email, hashed_password, is_active, '
                "is_superuser, is_verified) VALUES (:id, :email, '', true, false, true)"
            ),
            {"id": user_id, "email": f"prompt-skills-{user_id.hex[:8]}@example.com"},
        )
    yield user_id
    with engine.begin() as conn:
        conn.execute(
            text(
                "DELETE FROM file_record WHERE file_id IN ("
                " SELECT v.bundle_file_id FROM plugin_version v"
                " JOIN plugin p ON p.id = v.plugin_id WHERE p.author_user_id = :id)"
            ),
            {"id": user_id},
        )
        conn.execute(
            text("DELETE FROM plugin WHERE author_user_id = :id"), {"id": user_id}
        )
        conn.execute(text('DELETE FROM "user" WHERE id = :id'), {"id": user_id})


def _add_prompt(
    conn: Connection,
    *,
    prompt: str,
    content: str,
    user_id: UUID | None,
    active: bool = True,
) -> None:
    conn.execute(
        text(
            "INSERT INTO inputprompt (prompt, content, active, is_public, user_id) "
            "VALUES (:prompt, :content, :active, :is_public, :user_id)"
        ),
        {
            "prompt": prompt,
            "content": content,
            "active": active,
            "is_public": user_id is None,
            "user_id": user_id,
        },
    )


def _add_existing_skill(conn: Connection, user_id: UUID, name: str) -> None:
    marketplace_id = uuid4()
    conn.execute(
        text(
            "INSERT INTO plugin_marketplace (id, kind, name, owner_user_id) "
            "VALUES (:id, 'user_uploads', 'My uploads', :user_id)"
        ),
        {"id": marketplace_id, "user_id": user_id},
    )
    conn.execute(
        text(
            "INSERT INTO plugin (id, name, description, marketplace_id, "
            "author_user_id, current_version_id) "
            "VALUES (:id, :name, '', :marketplace_id, :user_id, :version_id)"
        ),
        {
            "id": uuid4(),
            "name": name,
            "marketplace_id": marketplace_id,
            "user_id": user_id,
            "version_id": uuid4(),
        },
    )


_LONG_PROMPT = "Use this example. " * 20_000


def test_prompt_shortcuts_become_personal_skills(engine: Engine, user_id: UUID) -> None:
    public_keyword = f"public-{uuid4().hex[:8]}"
    with engine.begin() as conn:
        _add_existing_skill(conn, user_id, "weekly-report")
        _add_prompt(
            conn,
            prompt="Weekly Report!",
            content="Summarize this week's changes in three bullets.",
            user_id=user_id,
        )
        _add_prompt(
            conn, prompt="weekly report", content="Draft the report.", user_id=user_id
        )
        _add_prompt(
            conn,
            prompt="Old",
            content="Translate to French.",
            user_id=user_id,
            active=False,
        )
        _add_prompt(conn, prompt="Empty", content="   ", user_id=user_id)
        _add_prompt(conn, prompt="Long", content=_LONG_PROMPT, user_id=user_id)
        _add_prompt(conn, prompt=public_keyword, content="Seeded.", user_id=None)

    upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision=REVISION)

    with engine.connect() as conn:
        assert conn.execute(text("SELECT to_regclass('inputprompt')")).scalar() is None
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
        assert (
            conn.execute(
                text("SELECT count(*) FROM plugin WHERE name = :name"),
                {"name": public_keyword},
            ).scalar_one()
            == 0
        )
        rows = conn.execute(
            text(
                """
                SELECT p.name, p.description, s.skill_md, s.frontmatter,
                       v.file_manifest, pref.enabled, f.file_origin
                FROM plugin p
                JOIN plugin_version v ON v.id = p.current_version_id
                JOIN plugin_skill s ON s.plugin_version_id = v.id
                JOIN user_plugin_preference pref
                  ON pref.plugin_id = p.id AND pref.user_id = p.author_user_id
                JOIN file_record f ON f.file_id = v.bundle_file_id
                WHERE p.author_user_id = :user_id
                """
            ),
            {"user_id": user_id},
        ).all()

    skills = {row.name: row for row in rows}
    assert set(skills) == {"weekly-report-2", "weekly-report-3", "old", "long"}

    first = skills["weekly-report-2"]
    assert first.skill_md.rstrip().endswith(
        "Summarize this week's changes in three bullets."
    )
    assert '"Weekly Report!"' in first.description
    assert first.frontmatter == {
        "name": "weekly-report-2",
        "description": first.description,
    }
    assert first.file_manifest == [
        {
            "path": "SKILL.md",
            "size": len(first.skill_md.encode()),
            "sha256": hashlib.sha256(first.skill_md.encode()).hexdigest(),
        }
    ]
    assert first.file_origin == "SKILL_BUNDLE"
    assert first.enabled
    assert skills["weekly-report-3"].skill_md.rstrip().endswith("Draft the report.")
    assert not skills["old"].enabled
    # Too long for SKILL.md, so it is kept whole in a file beside it.
    long = skills["long"]
    assert "prompt.md" in long.skill_md
    assert [entry["path"] for entry in long.file_manifest] == ["SKILL.md", "prompt.md"]
    assert long.file_manifest[1]["sha256"] == (
        hashlib.sha256(_LONG_PROMPT.encode()).hexdigest()
    )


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


def test_first_signup_after_no_auth_gets_the_placeholders_skills(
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
        _add_prompt(
            conn, prompt="Triage", content="Sort the bugs.", user_id=placeholder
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
            assert conn.execute(
                text(
                    "SELECT p.name FROM plugin p JOIN plugin_marketplace m "
                    "ON m.id = p.marketplace_id WHERE m.owner_user_id = :id "
                    "AND p.author_user_id = :id"
                ),
                {"id": signup},
            ).scalars().all() == ["triage"]
    finally:
        with engine.begin() as conn:
            conn.execute(
                text(f'DROP TRIGGER IF EXISTS {revision.TRIGGER_NAME} ON "user"')
            )
            conn.execute(text(f"DROP FUNCTION IF EXISTS {revision.FUNCTION_NAME}()"))
            for owner in (signup, placeholder):
                conn.execute(
                    text("DELETE FROM plugin WHERE author_user_id = :id"),
                    {"id": owner},
                )
                conn.execute(text('DELETE FROM "user" WHERE id = :id'), {"id": owner})
