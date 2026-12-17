"""add persona allow_delegation

Revision ID: a6b6d3d0da83
Revises: 129539374fe2
Create Date: 2026-12-16 11:20:00.000000

"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "a6b6d3d0da83"
down_revision = "129539374fe2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(
            "persona",
            sa.Column(
                "allow_delegation",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            ),
        ),
        "Adding persona.allow_delegation",
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("persona", "allow_delegation"),
        "Dropping persona.allow_delegation",
    )
