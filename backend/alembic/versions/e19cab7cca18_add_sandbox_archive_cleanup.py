"""add sandbox archive cleanup

Revision ID: e19cab7cca18
Revises: 60e708be4c35
Create Date: 2026-12-17 00:00:00.000000

"""

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "e19cab7cca18"
down_revision = "60e708be4c35"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sandbox_archive_cleanup",
        sa.Column("file_id", sa.String(), primary_key=True),
        sa.Column(
            "delete_after", sa.DateTime(timezone=True), nullable=False, index=True
        ),
        sa.Column("session_id", sa.UUID(), nullable=True),
    )
    op.create_table(
        "sandbox_purge_request",
        sa.Column("sandbox_id", sa.UUID(), primary_key=True),
        sa.Column(
            "purge_after", sa.DateTime(timezone=True), nullable=False, index=True
        ),
    )


def downgrade() -> None:
    op.drop_table("sandbox_purge_request")
    op.drop_table("sandbox_archive_cleanup")
