"""add plugin usage

plugin_usage has one row for each day on which a user used a plugin in chat.
The admin Plugins table counts the users of the last 30 days from it.

The foreign keys of the new table wait for open transactions on plugin and
user, so the table is created with a bounded lock wait.

Revision ID: b7dbadede2cd
Revises: 9d79084d7586
Create Date: 2026-12-14 20:39:41.042766

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "b7dbadede2cd"
down_revision = "9d79084d7586"
branch_labels = None
depends_on = None


def _create_plugin_usage() -> None:
    op.create_table(
        "plugin_usage",
        sa.Column("plugin_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("used_on", sa.Date(), nullable=False),
        sa.ForeignKeyConstraint(["plugin_id"], ["plugin.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("plugin_id", "user_id", "used_on"),
    )
    op.create_index("ix_plugin_usage_used_on", "plugin_usage", ["used_on"])


def upgrade() -> None:
    with_bounded_lock_wait(op.get_bind(), _create_plugin_usage, "Creating plugin_usage")


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_table("plugin_usage"),
        "Dropping plugin_usage",
    )
