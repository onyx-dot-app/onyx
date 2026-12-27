"""add missing_integration_ids to scheduled_task_run

The integrations that an automation run which failed as needing an
integration waits for (a JSON list of integration ids). The run continues
once each of them works for the task owner. Null for each other run, and for
the runs of earlier versions, which keep their behavior.

Revision ID: d2149f6e033c
Revises: b7dbadede2cd
Create Date: 2026-12-16 09:47:52.155638

ADD COLUMN of a nullable column with no default rewrites no row. It takes an
ACCESS EXCLUSIVE lock on scheduled_task_run for an instant, and the lock lasts
until this schema's migration transaction commits. The add runs with a short
lock_timeout and retries, so run updates do not queue long behind a waiting
ALTER TABLE.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "d2149f6e033c"
down_revision = "b7dbadede2cd"
branch_labels = None
depends_on = None

_TABLE = "scheduled_task_run"
_COLUMN = "missing_integration_ids"


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(
            _TABLE, sa.Column(_COLUMN, postgresql.JSONB(), nullable=True)
        ),
        f"Adding {_COLUMN} to {_TABLE}",
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column(_TABLE, _COLUMN),
        f"Dropping {_COLUMN} of {_TABLE}",
    )
