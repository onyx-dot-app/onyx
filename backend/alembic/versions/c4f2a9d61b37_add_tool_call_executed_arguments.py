"""add tool_call executed_arguments and approval_request reason

A tool call keeps the arguments it ran with when a plugin hook changed the
model's arguments. NULL otherwise; the model's history keeps
`tool_call_arguments`. An approval request keeps why a plugin hook asked for
it, for its card. NULL when no hook asked.

Each new nullable column needs an ACCESS EXCLUSIVE lock on its table. Chats
write the tables while they run. A bounded lock wait keeps the stall short.

Revision ID: c4f2a9d61b37
Revises: b3e8f1c27a94
Create Date: 2026-12-07 17:40:00.000000

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "c4f2a9d61b37"
down_revision = "b3e8f1c27a94"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(
            "tool_call",
            sa.Column("executed_arguments", postgresql.JSONB(), nullable=True),
        ),
        "Adding tool_call.executed_arguments",
    )
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(
            "approval_request", sa.Column("reason", sa.Text(), nullable=True)
        ),
        "Adding approval_request.reason",
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("approval_request", "reason"),
        "Dropping approval_request.reason",
    )
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("tool_call", "executed_arguments"),
        "Dropping tool_call.executed_arguments",
    )
