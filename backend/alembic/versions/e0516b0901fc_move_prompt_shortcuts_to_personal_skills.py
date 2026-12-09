"""Move each user's prompt shortcuts to personal skills, then drop them.

A user's saved prompt becomes a custom skill in the user's "My uploads": its
keyword is the skill name, and its text is the SKILL.md body. An inactive
prompt becomes a skill that is off for the user. Public prompts, which only
the removed startup seeding made, are dropped.

The revision commits the deploy's transaction before it converts the
prompts, as 9d8f310ac672 does, so the file store's own sessions never wait on a
lock that an earlier revision of the same deploy holds. Each prompt is
converted and deleted in one transaction, so a retry converts only the rest.
A prompt too long for SKILL.md is kept whole in a file beside it; a prompt
that still cannot be converted fails the upgrade before any prompt is lost.

Revision ID: e0516b0901fc
Revises: ed3195b6435c
Create Date: 2026-12-09 11:43:44.161248

"""

import hashlib
import io
import json
import re
import uuid
import zipfile

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.file_store.file_store import FileStore, get_default_file_store
from onyx.skills.bundle import SKILL_MD_MAX_BYTES, SKILL_MD_NAME, build_skill_md
from onyx.skills.ingest import IngestedBundle, ingest_skill_bundle
from onyx.skills.models import SKILL_NAME_MAX_LENGTH
from onyx.skills.naming import name_error, name_segment

# revision identifiers, used by Alembic.
revision = "e0516b0901fc"
down_revision = "ed3195b6435c"
branch_labels = None
depends_on = None

_FALLBACK_NAME = "prompt"
_KEYWORD_MAX_IN_DESCRIPTION = 100
_LONG_PROMPT_FILE = "prompt.md"


def _skill_description(keyword: str) -> str:
    shown = keyword.strip()[:_KEYWORD_MAX_IN_DESCRIPTION] or _FALLBACK_NAME
    return (
        f'Saved prompt "{shown}", moved from prompt shortcuts. '
        "Use it only when the user picks it."
    )


def _free_name(keyword: str, taken: set[str]) -> str:
    base = name_segment(keyword, _FALLBACK_NAME)
    if name_error(base, "skill name") is not None:
        base = _FALLBACK_NAME
    name = base
    number = 2
    while name in taken:
        suffix = f"-{number}"
        name = base[: SKILL_NAME_MAX_LENGTH - len(suffix)].rstrip("-") + suffix
        number += 1
    taken.add(name)
    return name


def _user_uploads_id(bind: Session, user_id: uuid.UUID) -> uuid.UUID:
    marketplace_id = uuid.UUID(
        hashlib.md5(
            f"user_uploads:{user_id}".encode(), usedforsecurity=False
        ).hexdigest()
    )
    bind.execute(
        sa.text(
            """
            INSERT INTO plugin_marketplace
                (id, kind, name, owner_user_id, default_installation_policy)
            VALUES (:id, 'user_uploads', 'My uploads', :user_id, 'AVAILABLE')
            ON CONFLICT DO NOTHING
            """
        ),
        {"id": marketplace_id, "user_id": user_id},
    )
    return bind.execute(
        sa.text(
            "SELECT id FROM plugin_marketplace "
            "WHERE kind = 'user_uploads' AND owner_user_id = :user_id"
        ),
        {"user_id": user_id},
    ).scalar_one()


def _ingest(
    keyword: str, name: str, content: str, file_store: FileStore
) -> IngestedBundle:
    description = _skill_description(keyword)
    skill_md = build_skill_md(
        name=name, description=description, instructions_markdown=content
    ).encode("utf-8")
    if len(skill_md) <= SKILL_MD_MAX_BYTES:
        return ingest_skill_bundle(skill_md, SKILL_MD_NAME, file_store)
    pointer = build_skill_md(
        name=name,
        description=description,
        instructions_markdown=f"Follow the saved prompt in {_LONG_PROMPT_FILE}.",
    )
    bundle = io.BytesIO()
    with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(SKILL_MD_NAME, pointer)
        archive.writestr(_LONG_PROMPT_FILE, content)
    return ingest_skill_bundle(bundle.getvalue(), f"{name}.zip", file_store)


def _insert_skill(
    bind: Session,
    ingested: IngestedBundle,
    marketplace_id: uuid.UUID,
    user_id: uuid.UUID,
    user_email: str,
    enabled: bool,
) -> None:
    content = ingested.content
    # New ids for each user's own data, not seeded rows.
    plugin_id = uuid.uuid4()  # migration-determinism: allow
    version_id = uuid.uuid4()  # migration-determinism: allow
    file_manifest = [entry.model_dump() for entry in content.file_manifest or []]
    bind.execute(
        sa.text(
            """
            INSERT INTO plugin
                (id, name, description, marketplace_id, author_user_id,
                 current_version_id)
            VALUES (:id, :name, :description, :marketplace_id, :user_id,
                    :version_id)
            """
        ),
        {
            "id": plugin_id,
            "name": ingested.canonical_name,
            "description": ingested.description,
            "marketplace_id": marketplace_id,
            "user_id": user_id,
            "version_id": version_id,
        },
    )
    bind.execute(
        sa.text(
            """
            INSERT INTO plugin_version
                (id, plugin_id, version_number, bundle_file_id, bundle_sha256,
                 is_valid, file_manifest, unpacked_size_bytes, file_count,
                 created_by_user_id, created_by_email)
            VALUES (:id, :plugin_id, 1, :bundle_file_id, :bundle_sha256,
                    :is_valid, :file_manifest, :unpacked_size_bytes, :file_count,
                    :user_id, :user_email)
            """
        ).bindparams(sa.bindparam("file_manifest", type_=postgresql.JSONB)),
        {
            "id": version_id,
            "plugin_id": plugin_id,
            "bundle_file_id": content.bundle_file_id,
            "bundle_sha256": content.bundle_sha256,
            "is_valid": content.is_valid,
            "file_manifest": file_manifest,
            "unpacked_size_bytes": content.unpacked_size_bytes,
            "file_count": content.file_count,
            "user_id": user_id,
            "user_email": user_email,
        },
    )
    [skill] = content.skills
    bind.execute(
        sa.text(
            """
            INSERT INTO plugin_skill
                (id, plugin_version_id, path, skill_md, frontmatter)
            VALUES (:id, :version_id, :path, :skill_md, CAST(:frontmatter AS jsonb))
            """
        ),
        {
            "id": uuid.uuid4(),  # migration-determinism: allow
            "version_id": version_id,
            "path": skill.path,
            "skill_md": skill.skill_md,
            "frontmatter": json.dumps(skill.frontmatter),
        },
    )
    bind.execute(  # migration-determinism: allow - enabled_at is the move time
        sa.text(
            """
            INSERT INTO user_plugin_preference
                (user_id, plugin_id, enabled, enabled_at)
            VALUES (:user_id, :plugin_id, :enabled,
                    CASE WHEN :enabled THEN now() ELSE NULL END)
            """
        ),
        {"user_id": user_id, "plugin_id": plugin_id, "enabled": enabled},
    )


def _saved_prompts(bind: sa.Connection) -> list[sa.Row]:
    return list(
        bind.execute(
            sa.text(
                """
                SELECT p.id, p.prompt, p.content, p.active, p.user_id, u.email
                FROM inputprompt p
                JOIN "user" u ON u.id = p.user_id
                WHERE p.user_id IS NOT NULL AND NOT p.is_public
                ORDER BY p.user_id, p.id
                """
            )
        ).all()
    )


def _move_prompts_to_skills(prompts: list[sa.Row]) -> None:
    file_store = get_default_file_store()
    for prompt_id, keyword, content, active, user_id, email in prompts:
        with get_session_with_current_tenant() as db_session:
            # An empty prompt has nothing to keep.
            if content.strip():
                marketplace_id = _user_uploads_id(db_session, user_id)
                taken = set(
                    db_session.execute(
                        sa.text("SELECT name FROM plugin WHERE marketplace_id = :id"),
                        {"id": marketplace_id},
                    ).scalars()
                )
                name = _free_name(keyword, taken)
                _insert_skill(
                    db_session,
                    _ingest(keyword, name, content, file_store),
                    marketplace_id,
                    user_id,
                    email,
                    enabled=bool(active),
                )
            db_session.execute(
                sa.text("DELETE FROM inputprompt WHERE id = :id"), {"id": prompt_id}
            )
            db_session.commit()


# f7ca3e2f45d9 installs this function on a deployment that ran without auth,
# for the first user to register. It moved the placeholder user's prompts, so
# it now moves the skills made from them: deleting the placeholder fails while
# its "My uploads" holds a plugin.
_NO_AUTH_FUNCTION = "migrate_no_auth_data_to_user"
_NO_AUTH_PROMPT_UPDATE = re.compile(
    r'-- Migrate inputprompt[^\n]*\n(\s*)UPDATE "inputprompt"[^;]*;'
)
_NO_AUTH_SKILLS_MARKER = "-- Migrate the skills made from prompt shortcuts"
_NO_AUTH_SKILLS_TRANSFER = (
    _NO_AUTH_SKILLS_MARKER
    + '\n\\1UPDATE "plugin_marketplace" SET owner_user_id = NEW.id'
    " WHERE owner_user_id = placeholder_uuid AND kind = 'user_uploads';"
    '\n\\1UPDATE "plugin" SET author_user_id = NEW.id'
    " WHERE author_user_id = placeholder_uuid;"
    '\n\\1UPDATE "user_plugin_preference" SET user_id = NEW.id'
    " WHERE user_id = placeholder_uuid;"
)


def _move_prompt_update_of_no_auth_function(bind: sa.Connection) -> None:
    definition = bind.execute(
        sa.text(
            """
            SELECT pg_get_functiondef(p.oid)
            FROM pg_proc p
            JOIN pg_namespace n ON n.oid = p.pronamespace
            WHERE p.proname = :name AND n.nspname = current_schema()
            """
        ),
        {"name": _NO_AUTH_FUNCTION},
    ).scalar_one_or_none()
    if definition is None:
        return
    if _NO_AUTH_SKILLS_MARKER in definition:
        return
    updated, count = _NO_AUTH_PROMPT_UPDATE.subn(_NO_AUTH_SKILLS_TRANSFER, definition)
    if count != 1:
        raise RuntimeError(
            f"Bug: {_NO_AUTH_FUNCTION} has {count} inputprompt updates, not 1."
        )
    # text() escapes the body's `%` for the driver; it holds no `:name`.
    bind.execute(sa.text(updated))


def upgrade() -> None:
    bind = op.get_bind()
    _move_prompt_update_of_no_auth_function(bind)
    # env.py owns the transaction, so Alembic's autocommit_block cannot be used.
    prompts = _saved_prompts(bind)
    bind.commit()
    _move_prompts_to_skills(prompts)
    op.drop_table("inputprompt__user")
    op.drop_table("inputprompt")
    op.drop_column("user_preferences", "shortcut_enabled")


def downgrade() -> None:
    op.add_column(
        "user_preferences",
        sa.Column(
            "shortcut_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.create_table(
        "inputprompt",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("prompt", sa.String(), nullable=False),
        sa.Column("content", sa.String(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("is_public", sa.Boolean(), nullable=False),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("user.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.UniqueConstraint("prompt", "user_id", name="uq_inputprompt_prompt_user_id"),
    )
    op.create_index(
        "uq_inputprompt_prompt_public",
        "inputprompt",
        ["prompt"],
        unique=True,
        postgresql_where=sa.text("user_id IS NULL"),
    )
    op.create_table(
        "inputprompt__user",
        sa.Column(
            "input_prompt_id",
            sa.Integer(),
            sa.ForeignKey("inputprompt.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("user.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("disabled", sa.Boolean(), nullable=False),
    )
