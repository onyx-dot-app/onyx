"""Add mentions to scheduled tasks.

A task keeps the skills and integrations that its owner picked with `/` in
the prompt. Each run sends them with the prompt, as a chat message does.

Revision ID: a3c9e17f5b42
Revises: c4e8a1f2d9b3
Create Date: 2026-12-18 12:00:00.000000

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait


revision = "a3c9e17f5b42"
down_revision = "c4e8a1f2d9b3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(
            "scheduled_task",
            sa.Column(
                "mentions",
                postgresql.JSONB(),
                nullable=False,
                server_default=sa.text("'[]'::jsonb"),
            ),
        ),
        "Adding mentions to scheduled_task",
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("scheduled_task", "mentions"),
        "Dropping mentions from scheduled_task",
    )
