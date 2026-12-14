"""add sends_chat_file_ids to mcp_server

Whether Onyx sends the chat session ID and the chat's file IDs in the MCP
_meta of each tool call to the server. Existing servers do not.

Revision ID: 3cf78418e86f
Revises: a4c7e1f93b20
Create Date: 2026-12-07 15:30:00.000000

ADD COLUMN with a constant default takes a brief ACCESS EXCLUSIVE lock on
mcp_server and does not rewrite the table. The table has one row per MCP
server, and chat turns read it.
"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait


# revision identifiers, used by Alembic.
revision = "3cf78418e86f"
down_revision = "a4c7e1f93b20"
branch_labels = None
depends_on = None

_TABLE = "mcp_server"
_COLUMN = "sends_chat_file_ids"


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(
            _TABLE,
            sa.Column(_COLUMN, sa.Boolean(), nullable=False, server_default=sa.false()),
        ),
        f"Adding {_COLUMN} to {_TABLE}",
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column(_TABLE, _COLUMN),
        f"Dropping {_COLUMN} from {_TABLE}",
    )
