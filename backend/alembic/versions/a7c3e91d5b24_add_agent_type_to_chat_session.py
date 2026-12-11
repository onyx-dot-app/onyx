"""add agent_type to chat_session

The name of the agent definition that a chat subagent was started with
(`onyx.skills.models.AgentDefinition`). Null for a root chat and for a
subagent with no type. It is a column, not a field of `restoration_config`,
so that code from before this revision still reads the row: that code
refuses an unknown field of the configuration and ignores this column.

Revision ID: a7c3e91d5b24
Revises: 9c4b2e7f1a3d
Create Date: 2026-12-03 20:10:00.000000

ADD COLUMN of a nullable column with no default rewrites no row. It takes an
ACCESS EXCLUSIVE lock on chat_session for an instant, and the lock lasts until
this schema's migration transaction commits. The add runs with a short
lock_timeout and retries, so chat reads and writes do not queue long behind
a waiting ALTER TABLE.
"""

import sqlalchemy as sa
from alembic import op

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "a7c3e91d5b24"
down_revision = "9c4b2e7f1a3d"
branch_labels = None
depends_on = None

_TABLE = "chat_session"
_COLUMN = "agent_type"


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(_TABLE, sa.Column(_COLUMN, sa.String(), nullable=True)),
        f"Adding {_COLUMN} to {_TABLE}",
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column(_TABLE, _COLUMN),
        f"Dropping {_COLUMN} of {_TABLE}",
    )
