"""Add mentions to scheduled tasks.

A task keeps the skills and integrations that its owner picked with `/` in
the prompt. Each run sends them with the prompt, as a chat message does.

Revision ID: a3c9e17f5b42
Revises: bcace6e80f4e
Create Date: 2026-12-18 12:00:00.000000

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait


revision = "a3c9e17f5b42"
down_revision = "bcace6e80f4e"
branch_labels = None
depends_on = None

_TABLE = "scheduled_task"
_COLUMN = "mentions"


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(
            _TABLE,
            sa.Column(
                _COLUMN,
                postgresql.JSONB(),
                nullable=False,
                server_default=sa.text("'[]'::jsonb"),
            ),
        ),
        f"Adding {_COLUMN} to {_TABLE}",
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column(_TABLE, _COLUMN),
        f"Dropping {_COLUMN} from {_TABLE}",
    )
