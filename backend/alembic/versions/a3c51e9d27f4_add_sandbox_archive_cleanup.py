"""add sandbox_archive_cleanup

Revision ID: a3c51e9d27f4
Revises: 6ab506e3279f
Create Date: 2026-12-10 20:00:00.000000

"""

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "a3c51e9d27f4"
down_revision = "6ab506e3279f"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sandbox_archive_cleanup",
        sa.Column("file_id", sa.String(), primary_key=True),
        sa.Column(
            "delete_after",
            sa.DateTime(timezone=True),
            nullable=False,
            index=True,
        ),
        sa.Column("session_id", sa.UUID(), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("sandbox_archive_cleanup")
