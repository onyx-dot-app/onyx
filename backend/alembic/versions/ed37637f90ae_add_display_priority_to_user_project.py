"""add display_priority to user_project

The place of a project in its owner's list, lowest first. Null for a project
that the user has not placed: those come after the placed ones, by id. The
user sets the order by hand, so nothing else writes this column.

Revision ID: ed37637f90ae
Revises: c7e3dabc835a
Create Date: 2026-12-16 18:30:00.000000

ADD COLUMN of a nullable column with no default rewrites no row. It takes an
ACCESS EXCLUSIVE lock on user_project for an instant, and the lock lasts until
this schema's migration transaction commits. The add runs with a short
lock_timeout and retries, so project reads and writes do not queue long
behind a waiting ALTER TABLE.
"""

import sqlalchemy as sa
from alembic import op

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "ed37637f90ae"
down_revision = "c7e3dabc835a"
branch_labels = None
depends_on = None

_TABLE = "user_project"
_COLUMN = "display_priority"


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(_TABLE, sa.Column(_COLUMN, sa.Integer(), nullable=True)),
        f"Adding {_COLUMN} to {_TABLE}",
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column(_TABLE, _COLUMN),
        f"Dropping {_COLUMN} of {_TABLE}",
    )
