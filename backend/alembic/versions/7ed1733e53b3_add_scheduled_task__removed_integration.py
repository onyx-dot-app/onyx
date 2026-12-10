"""add scheduled_task__removed_integration

Revision ID: 7ed1733e53b3
Revises: 6472d205795d
Create Date: 2026-12-08 23:50:00.000000

"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision = "7ed1733e53b3"
down_revision = "6472d205795d"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "scheduled_task__removed_integration",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "scheduled_task_id",
            postgresql.UUID(as_uuid=True),
            nullable=False,
            index=True,
        ),
        sa.Column("integration_name", sa.String(), nullable=False),
        sa.Column(
            "removed_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_table("scheduled_task__removed_integration")
