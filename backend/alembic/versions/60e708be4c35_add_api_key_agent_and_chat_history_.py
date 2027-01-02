"""add api key agent and chat history settings

An API key can be restricted to a list of agents (api_key__persona, with
api_key.restrict_personas), and can lose the right to list and search its
user's chats (api_key.can_read_chat_history). Existing keys keep their
behavior: no restriction, and chat history on.

Revision ID: 60e708be4c35
Revises: c7e3dabc835a
Create Date: 2026-12-16 12:44:10.410985

ADD COLUMN with a constant default rewrites no row. It takes an ACCESS
EXCLUSIVE lock on api_key for an instant, and the lock lasts until this
schema's migration transaction commits. Each add runs with a short
lock_timeout and retries, so authentication reads do not queue long behind a
waiting ALTER TABLE. Creating api_key__persona locks api_key and persona
for its foreign keys, so it waits the same way.
"""

import sqlalchemy as sa
from alembic import op

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "60e708be4c35"
down_revision = "c7e3dabc835a"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(
            "api_key",
            sa.Column(
                "restrict_personas",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            ),
        ),
        "Adding restrict_personas to api_key",
    )
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(
            "api_key",
            sa.Column(
                "can_read_chat_history",
                sa.Boolean(),
                nullable=False,
                server_default=sa.true(),
            ),
        ),
        "Adding can_read_chat_history to api_key",
    )

    def create_api_key__persona() -> None:
        op.create_table(
            "api_key__persona",
            sa.Column("api_key_id", sa.Integer(), nullable=False),
            sa.Column("persona_id", sa.Integer(), nullable=False),
            sa.ForeignKeyConstraint(["api_key_id"], ["api_key.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["persona_id"], ["persona.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("api_key_id", "persona_id"),
        )
        op.create_index(
            "ix_api_key__persona_persona_id", "api_key__persona", ["persona_id"]
        )

    # The foreign keys lock api_key and persona.
    with_bounded_lock_wait(
        op.get_bind(), create_api_key__persona, "Creating api_key__persona"
    )


def downgrade() -> None:
    def drop_api_key__persona() -> None:
        op.drop_index("ix_api_key__persona_persona_id", table_name="api_key__persona")
        op.drop_table("api_key__persona")

    with_bounded_lock_wait(
        op.get_bind(), drop_api_key__persona, "Dropping api_key__persona"
    )
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("api_key", "can_read_chat_history"),
        "Dropping can_read_chat_history of api_key",
    )
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("api_key", "restrict_personas"),
        "Dropping restrict_personas of api_key",
    )
