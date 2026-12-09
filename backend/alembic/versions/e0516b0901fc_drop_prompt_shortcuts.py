"""Drop prompt shortcuts.

Skills replace them. Saved prompts are not kept.

Revision ID: e0516b0901fc
Revises: ed3195b6435c
Create Date: 2026-12-09 11:43:44.161248

"""

import re

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "e0516b0901fc"
down_revision = "ed3195b6435c"
branch_labels = None
depends_on = None

# f7ca3e2f45d9 installs this function on a deployment that ran without auth,
# for the first user to register. It moves the placeholder user's prompts, so
# the first sign-up would fail once the table is gone.
_NO_AUTH_FUNCTION = "migrate_no_auth_data_to_user"
_NO_AUTH_PROMPT_UPDATE = re.compile(
    r'\s*-- Migrate inputprompt[^\n]*\n\s*UPDATE "inputprompt"[^;]*;'
)


def _remove_prompt_update_from_no_auth_function(bind: sa.Connection) -> None:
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
    # A rollback and a second upgrade find the update already removed.
    if count == 0:
        return
    # text() escapes the body's `%` for the driver; it holds no `:name`.
    bind.execute(sa.text(updated))


def _drop() -> None:
    op.drop_table("inputprompt__user")
    op.drop_table("inputprompt")
    op.drop_column("user_preferences", "shortcut_enabled")


def upgrade() -> None:
    bind = op.get_bind()
    _remove_prompt_update_from_no_auth_function(bind)
    # The drops lock "user" through the foreign keys, and user_preferences.
    with_bounded_lock_wait(bind, _drop, "drop prompt shortcuts")


def _recreate() -> None:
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


def downgrade() -> None:
    with_bounded_lock_wait(op.get_bind(), _recreate, "recreate prompt shortcuts")
