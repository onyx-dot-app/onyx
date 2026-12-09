"""add tool argument header columns

Revision ID: 3a7c5e91d2b4
Revises: 3cf78418e86f
Create Date: 2026-12-03 20:00:00.000000

Adds nullable JSONB columns with the request header values that the agent's
tool argument overrides read: chat_session.tool_argument_headers, which turns
that the server starts read, such as a turn after an approval, and
chat_input.argument_headers, the values of the request that queued a message.

ADD COLUMN of a nullable column with no default changes only the catalog, but
it takes an ACCESS EXCLUSIVE lock on the table, which chat requests read. Each
change runs with a bounded lock wait, so chat queries do not queue long behind
a waiting ALTER TABLE.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait


# revision identifiers, used by Alembic.
revision = "3a7c5e91d2b4"
down_revision = "3cf78418e86f"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(
            "chat_session",
            sa.Column("tool_argument_headers", postgresql.JSONB(), nullable=True),
        ),
        "add chat_session.tool_argument_headers",
    )
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(
            "chat_input",
            sa.Column("argument_headers", postgresql.JSONB(), nullable=True),
        ),
        "add chat_input.argument_headers",
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("chat_input", "argument_headers"),
        "drop chat_input.argument_headers",
    )
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("chat_session", "tool_argument_headers"),
        "drop chat_session.tool_argument_headers",
    )
