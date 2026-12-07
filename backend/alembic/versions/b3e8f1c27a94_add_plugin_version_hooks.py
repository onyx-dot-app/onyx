"""add plugin_version hooks

A plugin version keeps the entries of its hook config (Claude Code hook spec),
both the ones Onyx runs and the ones it skips. NULL for a version stored
before hooks were read.

The new nullable column needs an ACCESS EXCLUSIVE lock on plugin_version.
A bounded lock wait keeps the stall short.

Revision ID: b3e8f1c27a94
Revises: 3cf78418e86f
Create Date: 2026-12-07 14:05:00.000000

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "b3e8f1c27a94"
down_revision = "3cf78418e86f"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(
            "plugin_version",
            sa.Column("hooks", postgresql.JSONB(), nullable=True),
        ),
        "Adding plugin_version.hooks",
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("plugin_version", "hooks"),
        "Dropping plugin_version.hooks",
    )
