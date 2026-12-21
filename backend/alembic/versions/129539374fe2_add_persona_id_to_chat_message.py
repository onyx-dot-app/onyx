"""add persona_id to chat_message

Revision ID: 129539374fe2
Revises: 0a34916268a7
Create Date: 2026-12-15 12:38:15.267378

"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "129539374fe2"
down_revision = "0a34916268a7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    def add() -> None:
        op.add_column(
            "chat_message", sa.Column("persona_id", sa.Integer(), nullable=True)
        )
        op.create_foreign_key(
            "chat_message_persona_id_fkey",
            "chat_message",
            "persona",
            ["persona_id"],
            ["id"],
            # All rows are NULL, so it needs no VALIDATE.
            postgresql_not_valid=True,
        )

    with_bounded_lock_wait(op.get_bind(), add, "Adding chat_message.persona_id")


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("chat_message", "persona_id"),
        "Dropping chat_message.persona_id",
    )
