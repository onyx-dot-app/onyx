"""add persona_id to chat_message

The agent that answered an assistant message. NULL on old rows means the
session's agent answered.

chat_message is large and every chat turn writes to it. The new column and
the foreign key need short locks on it, so both run in a bounded lock wait.
All existing rows are NULL, so the foreign key is added NOT VALID and needs no
validation.

Revision ID: 129539374fe2
Revises: 60e708be4c35
Create Date: 2026-12-15 12:38:15.267378

"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "129539374fe2"
down_revision = "60e708be4c35"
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
            postgresql_not_valid=True,
        )

    with_bounded_lock_wait(op.get_bind(), add, "Adding chat_message.persona_id")


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("chat_message", "persona_id"),
        "Dropping chat_message.persona_id",
    )
