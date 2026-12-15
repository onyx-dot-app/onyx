"""add trace_id to chat_message

A nullable column without a default changes only the catalog. The change
runs in with_bounded_lock_wait, so a long chat_message writer cannot queue
other chats behind the brief ACCESS EXCLUSIVE lock.

Revision ID: af466cca309b
Revises: 19193600e40c
Create Date: 2026-12-14 16:07:44.994409

"""

import sqlalchemy as sa

from alembic import op
from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "af466cca309b"
down_revision = "19193600e40c"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(
            "chat_message", sa.Column("trace_id", sa.String(), nullable=True)
        ),
        "Adding chat_message.trace_id",
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("chat_message", "trace_id"),
        "Dropping chat_message.trace_id",
    )
