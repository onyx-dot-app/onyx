"""chat_message.is_deep_research

Marks the answer of a deep research turn, so the playground can count a
user's runs. Existing answers are not deep research.

Revision ID: 3f1c9a7e2d4b
Revises: ee50cd20b2b7
Create Date: 2026-11-29 12:00:00.000000

"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait


# revision identifiers, used by Alembic.
revision = "3f1c9a7e2d4b"
down_revision = "ee50cd20b2b7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(
            "chat_message",
            sa.Column(
                "is_deep_research",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            ),
        ),
        "Adding chat_message.is_deep_research",
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("chat_message", "is_deep_research"),
        "Dropping chat_message.is_deep_research",
    )
