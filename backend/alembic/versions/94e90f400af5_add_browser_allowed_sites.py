"""add browser allowed sites

The sites that the sandbox browser uses without asking: a user's list in
user_preferences, and an automation's list in scheduled_task.

Each new column has a constant default, so the add changes only the catalog,
but it needs an ACCESS EXCLUSIVE lock. A bounded lock wait keeps the stall
short.

Revision ID: 94e90f400af5
Revises: bcace6e80f4e
Create Date: 2026-12-22 13:50:00.000000

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "94e90f400af5"
down_revision = "bcace6e80f4e"
branch_labels = None
depends_on = None

_TABLES = ("user_preferences", "scheduled_task")


def upgrade() -> None:
    for table in _TABLES:
        with_bounded_lock_wait(
            op.get_bind(),
            lambda table=table: op.add_column(
                table,
                sa.Column(
                    "browser_allowed_sites",
                    postgresql.ARRAY(sa.String()),
                    nullable=False,
                    server_default="{}",
                ),
            ),
            f"Adding {table}.browser_allowed_sites",
        )


def downgrade() -> None:
    for table in _TABLES:
        with_bounded_lock_wait(
            op.get_bind(),
            lambda table=table: op.drop_column(table, "browser_allowed_sites"),
            f"Dropping {table}.browser_allowed_sites",
        )
