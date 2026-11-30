"""chat_message.is_deep_research

Marks the answer of a deep research turn, so the playground can count a
user's runs. Existing answers are not deep research.

Revision ID: 3f1c9a7e2d4b
Revises: db8e1bfe4729
Create Date: 2026-11-29 12:00:00.000000

"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "3f1c9a7e2d4b"
down_revision = "db8e1bfe4729"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "chat_message",
        sa.Column(
            "is_deep_research",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )


def downgrade() -> None:
    op.drop_column("chat_message", "is_deep_research")
