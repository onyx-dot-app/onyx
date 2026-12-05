"""add plugin version hooks

A plugin version keeps the PreToolUse hooks that Onyx runs, with the text of
each script. NULL for a skill version and for a version from before Onyx read
hooks.

Revision ID: c4a1e8f2b7d3
Revises: 7d4e2b9c1f60
Create Date: 2026-12-05 03:10:12.000000

"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "c4a1e8f2b7d3"
down_revision = "7d4e2b9c1f60"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "plugin_version",
        sa.Column("hooks", postgresql.JSONB(), nullable=True),
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("plugin_version", "hooks"),
        "drop plugin_version.hooks",
    )
