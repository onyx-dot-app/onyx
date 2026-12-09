"""Move each user's prompt shortcuts to personal skills, then drop them.

A user's saved prompt becomes a custom skill in the user's "My uploads": its
keyword is the skill name, and its text is the SKILL.md body. An inactive
prompt becomes a skill that is off for the user. Public prompts, which only
the removed startup seeding made, are dropped.

Each file record is written on the migration's connection, in a savepoint, so
it commits with the deploy and never waits on a lock that an earlier revision
of the same deploy holds.

Revision ID: e0516b0901fc
Revises: ed3195b6435c
Create Date: 2026-12-09 11:43:44.161248

"""

import hashlib
import json
import re
import uuid

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.file_store import get_default_file_store
from onyx.skills.bundle import SKILL_MD_NAME, build_skill_md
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


def _user_uploads_id(bind: sa.Connection, user_id: uuid.UUID) -> uuid.UUID:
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
    db_session: Session, keyword: str, name: str, content: str
) -> IngestedBundle | None:
    try:
        skill_md = build_skill_md(
            name=name,
            description=_skill_description(keyword),
            instructions_markdown=content,
        )
        return ingest_skill_bundle(
            skill_md.encode("utf-8"),
            SKILL_MD_NAME,
            get_default_file_store(),
            db_session=db_session,
        )
    except OnyxError as exc:
        print(f"Skipping prompt shortcut '{keyword}': {exc.detail}")
        return None


def _insert_skill(
    bind: sa.Connection,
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


def _move_prompts_to_skills(bind: sa.Connection) -> None:
    prompts = bind.execute(
        sa.text(
            """
            SELECT p.prompt, p.content, p.active, p.user_id, u.email
            FROM inputprompt p
            JOIN "user" u ON u.id = p.user_id
            WHERE p.user_id IS NOT NULL AND NOT p.is_public
            ORDER BY p.user_id, p.id
            """
        )
    ).all()
    # save_file commits its session: with a savepoint, that keeps the record
    # in the deploy's transaction.
    db_session = Session(bind=bind, join_transaction_mode="create_savepoint")
    taken_by_user: dict[uuid.UUID, set[str]] = {}
    marketplace_by_user: dict[uuid.UUID, uuid.UUID] = {}
    for keyword, content, active, user_id, email in prompts:
        if user_id not in marketplace_by_user:
            marketplace_id = _user_uploads_id(bind, user_id)
            marketplace_by_user[user_id] = marketplace_id
            taken_by_user[user_id] = set(
                bind.execute(
                    sa.text("SELECT name FROM plugin WHERE marketplace_id = :id"),
                    {"id": marketplace_id},
                ).scalars()
            )
        name = _free_name(keyword, taken_by_user[user_id])
        ingested = _ingest(db_session, keyword, name, content)
        if ingested is None:
            continue
        _insert_skill(
            bind,
            ingested,
            marketplace_by_user[user_id],
            user_id,
            email,
            enabled=bool(active),
        )


# f7ca3e2f45d9 installs this function on a deployment that ran without auth,
# for the first user to register. It updates inputprompt, so it fails once the
# table is gone.
_NO_AUTH_FUNCTION = "migrate_no_auth_data_to_user"
_NO_AUTH_PROMPT_UPDATE = re.compile(
    r'\s*-- Migrate inputprompt[^\n]*\n\s*UPDATE "inputprompt"[^;]*;'
)


def _drop_prompt_update_from_no_auth_function(bind: sa.Connection) -> None:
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
    updated, count = _NO_AUTH_PROMPT_UPDATE.subn("", definition)
    if count != 1:
        raise RuntimeError(
            f"Bug: {_NO_AUTH_FUNCTION} has {count} inputprompt updates, not 1."
        )
    # text() escapes the body's `%` for the driver; it holds no `:name`.
    bind.execute(sa.text(updated))


def upgrade() -> None:
    bind = op.get_bind()
    _move_prompts_to_skills(bind)
    _drop_prompt_update_from_no_auth_function(bind)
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
