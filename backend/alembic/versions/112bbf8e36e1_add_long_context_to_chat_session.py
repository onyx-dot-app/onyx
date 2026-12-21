"""add long_context to chat_session

Revision ID: 112bbf8e36e1
Revises: bcace6e80f4e
Create Date: 2026-12-19 21:13:00.120397

"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait


# revision identifiers, used by Alembic.
revision = "112bbf8e36e1"
down_revision = "bcace6e80f4e"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # A constant default only changes the catalog, so the table is not
    # rewritten; the lock is short.
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(
            "chat_session",
            sa.Column(
                "long_context",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            ),
            if_not_exists=True,
        ),
        "Adding chat_session.long_context",
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("chat_session", "long_context"),
        "Dropping chat_session.long_context",
    )
