"""chat_message.is_multi_model_response

Marks the answers of a multi-model turn, so a client can tell them from
regenerated versions of one answer. Both kinds are sibling answers with a model
name.

The backfill marks existing answers that share their question and their
`time_sent`. One send reserves all answers of a multi-model turn in one
transaction, and `time_sent` defaults to the transaction's start time, so those
answers share it. Each regeneration reserves its answer in its own transaction.

The backfill runs after the column commits, so chat reads and writes continue
while it scans chat_message. A retry after a failed backfill finds the column.

Revision ID: b7d4e9a1c2f3
Revises: c4a1e7d92b3f
Create Date: 2026-12-07 12:00:00.000000

"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_catalog import column_names
from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait


# revision identifiers, used by Alembic.
revision = "b7d4e9a1c2f3"
down_revision = "c4a1e7d92b3f"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if "is_multi_model_response" not in column_names(bind, "chat_message"):
        with_bounded_lock_wait(
            bind,
            lambda: op.add_column(
                "chat_message",
                sa.Column(
                    "is_multi_model_response",
                    sa.Boolean(),
                    nullable=False,
                    server_default=sa.false(),
                ),
            ),
            "Adding chat_message.is_multi_model_response",
        )
    # Release the ALTER TABLE lock before the backfill. env.py owns the
    # transaction, so Alembic's autocommit_block cannot be used.
    bind.commit()
    bind.execute(
        sa.text(
            """
            UPDATE chat_message AS answer
            SET is_multi_model_response = true
            FROM (
                SELECT parent_message_id, time_sent
                FROM chat_message
                WHERE message_type = 'ASSISTANT'
                    AND parent_message_id IS NOT NULL
                GROUP BY parent_message_id, time_sent
                HAVING count(*) >= 2
            ) AS turn
            WHERE answer.message_type = 'ASSISTANT'
                AND answer.parent_message_id = turn.parent_message_id
                AND answer.time_sent = turn.time_sent
            """
        )
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("chat_message", "is_multi_model_response"),
        "Dropping chat_message.is_multi_model_response",
    )
