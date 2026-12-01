"""add instructions to mcp_server

Revision ID: c8c50a3ce655
Revises: 78c400af5cba
Create Date: 2026-11-30 14:52:04.197344

"""

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "c8c50a3ce655"
down_revision = "78c400af5cba"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("mcp_server", sa.Column("instructions", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("mcp_server", "instructions")
