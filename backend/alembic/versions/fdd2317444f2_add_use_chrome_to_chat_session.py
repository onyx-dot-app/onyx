"""add use_chrome to chat_session

A nullable column without a default changes only the catalog. The change
runs in with_bounded_lock_wait, so a long chat_session writer cannot queue
other chats behind the brief ACCESS EXCLUSIVE lock.

Revision ID: fdd2317444f2
Revises: d7e8a88b8583
Create Date: 2026-12-07 12:30:00.000000

"""

import sqlalchemy as sa

from alembic import op
from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "fdd2317444f2"
down_revision = "d7e8a88b8583"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(
            "chat_session", sa.Column("use_chrome", sa.Boolean(), nullable=True)
        ),
        "Adding chat_session.use_chrome",
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("chat_session", "use_chrome"),
        "Dropping chat_session.use_chrome",
    )
