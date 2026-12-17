"""add persona allow_delegation

Revision ID: a6b6d3d0da83
Revises: 129539374fe2
Create Date: 2026-12-16 11:20:00.000000

"""

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "a6b6d3d0da83"
down_revision = "129539374fe2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "persona",
        sa.Column(
            "allow_delegation",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )


def downgrade() -> None:
    op.drop_column("persona", "allow_delegation")
