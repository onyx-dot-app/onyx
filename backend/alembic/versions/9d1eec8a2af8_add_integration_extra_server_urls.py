"""add integration extra server urls

Revision ID: 9d1eec8a2af8
Revises: 27da1e1a6243
Create Date: 2026-12-01 15:58:33.207470

"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "9d1eec8a2af8"
down_revision = "27da1e1a6243"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "integration",
        sa.Column(
            "extra_server_urls",
            postgresql.ARRAY(sa.String()),
            nullable=False,
            server_default="{}",
        ),
    )


def downgrade() -> None:
    op.drop_column("integration", "extra_server_urls")
