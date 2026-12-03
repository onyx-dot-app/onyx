"""add chat_session.tool_argument_headers

Revision ID: 3a7c5e91d2b4
Revises: 6fb778103ec0
Create Date: 2026-12-03 20:00:00.000000

Adds a nullable JSONB column with the request header values that the agent's
tool argument overrides read. Turns that the server starts, such as a turn
after an approval, read the values from it.

ADD COLUMN of a nullable column with no default changes only the catalog, but
it takes an ACCESS EXCLUSIVE lock on chat_session, which every chat request
reads. The change runs with a bounded lock wait, so chat queries do not queue
long behind a waiting ALTER TABLE.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait


# revision identifiers, used by Alembic.
revision = "3a7c5e91d2b4"
down_revision = "6fb778103ec0"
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


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("chat_session", "tool_argument_headers"),
        "drop chat_session.tool_argument_headers",
    )
