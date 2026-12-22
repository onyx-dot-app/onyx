"""Add mentions to scheduled tasks.

A task keeps the skills and integrations that its owner picked with `/` in
the prompt. Each run sends them with the prompt, as a chat message does.

Revision ID: a3c9e17f5b42
Revises: 0a34916268a7
Create Date: 2026-12-18 12:00:00.000000

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "a3c9e17f5b42"
down_revision = "0a34916268a7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "scheduled_task",
        sa.Column(
            "mentions",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )


def downgrade() -> None:
    op.drop_column("scheduled_task", "mentions")
