"""add task_queue_jobs.details

What the requestor asked a job for, so a page can describe a job that still
runs. For a usage report: the requestor and the period. Old API pods do not
write the column, so their jobs have no details.

Revision ID: b7d1e4a92c36
Revises: a3f5c2d18e94
Create Date: 2026-12-25 18:00:00.000000

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "b7d1e4a92c36"
down_revision = "a3f5c2d18e94"
branch_labels = None
depends_on = None

_TABLE = "task_queue_jobs"


def upgrade() -> None:
    def add_column() -> None:
        op.add_column(_TABLE, sa.Column("details", postgresql.JSONB(), nullable=True))

    with_bounded_lock_wait(op.get_bind(), add_column, f"Adding details to {_TABLE}")


def downgrade() -> None:
    def drop_column() -> None:
        op.drop_column(_TABLE, "details")

    with_bounded_lock_wait(
        op.get_bind(), drop_column, f"Dropping details from {_TABLE}"
    )
