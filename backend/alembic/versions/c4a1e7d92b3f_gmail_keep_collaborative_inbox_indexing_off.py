"""keep collaborative inbox indexing off for existing gmail connectors

With no index_collaborative_inboxes key, a Gmail connector that lists no group
indexes every Collaborative Inbox group, which needs a scope its service
account may lack. Those connectors keep indexing none.

Revision ID: c4a1e7d92b3f
Revises: a466739e2e2a
Create Date: 2026-12-04 17:30:00.000000

"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "c4a1e7d92b3f"
down_revision = "a466739e2e2a"
branch_labels = None
depends_on = None

_TOGGLE_KEY = "index_collaborative_inboxes"
_GROUPS_KEY = "collaborative_inbox_groups"

_connector = sa.table(
    "connector",
    sa.column("source", sa.String),
    sa.column("connector_specific_config", postgresql.JSONB),
)
_config = _connector.c.connector_specific_config
_is_gmail = _connector.c.source == "GMAIL"


def upgrade() -> None:
    lists_a_group = sa.case(
        (
            sa.func.jsonb_typeof(_config[_GROUPS_KEY]) == "array",
            sa.func.jsonb_array_length(_config[_GROUPS_KEY]) > 0,
        ),
        else_=False,
    )
    op.execute(
        sa.update(_connector)
        .where(_is_gmail, sa.not_(_config.has_key(_TOGGLE_KEY)), sa.not_(lists_a_group))
        .values(
            connector_specific_config=_config.concat(
                sa.func.jsonb_build_object(_TOGGLE_KEY, False)
            )
        )
    )


def downgrade() -> None:
    # The older config forbids the key.
    op.execute(
        sa.update(_connector)
        .where(_is_gmail, _config.has_key(_TOGGLE_KEY))
        .values(connector_specific_config=_config - _TOGGLE_KEY)
    )
