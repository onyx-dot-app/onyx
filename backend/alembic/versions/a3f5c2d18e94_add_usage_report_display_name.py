"""add usage_reports.display_name

The name that an admin gives a usage report. A report with no name shows its
period. Old API pods and workers do not write the column, so their reports
have no name.

Revision ID: a3f5c2d18e94
Revises: 6df789784adb
Create Date: 2026-12-25 12:00:00.000000

"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "a3f5c2d18e94"
down_revision = "6df789784adb"
branch_labels = None
depends_on = None

_TABLE = "usage_reports"


def upgrade() -> None:
    def add_column() -> None:
        op.add_column(_TABLE, sa.Column("display_name", sa.String(), nullable=True))

    with_bounded_lock_wait(
        op.get_bind(), add_column, f"Adding display_name to {_TABLE}"
    )


def downgrade() -> None:
    def drop_column() -> None:
        op.drop_column(_TABLE, "display_name")

    with_bounded_lock_wait(
        op.get_bind(), drop_column, f"Dropping display_name from {_TABLE}"
    )
