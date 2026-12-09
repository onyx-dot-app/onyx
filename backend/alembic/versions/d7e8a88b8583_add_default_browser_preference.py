"""add default browser preference

Revision ID: d7e8a88b8583
Revises: d26d57de2b06
Create Date: 2026-11-27 15:55:41.769266

A column with a constant default changes only the catalog. The change runs
in with_bounded_lock_wait, so a long user_preferences writer cannot queue
other requests behind the brief ACCESS EXCLUSIVE lock.
"""

import sqlalchemy as sa

from alembic import op
from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "d7e8a88b8583"
down_revision = "d26d57de2b06"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(
            "user_preferences",
            sa.Column(
                "default_browser",
                sa.String(),
                nullable=False,
                server_default="SANDBOX",
            ),
        ),
        "Adding user_preferences.default_browser",
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("user_preferences", "default_browser"),
        "Dropping user_preferences.default_browser",
    )
