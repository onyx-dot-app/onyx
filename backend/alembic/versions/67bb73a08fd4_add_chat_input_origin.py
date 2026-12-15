"""add_chat_input_origin

Save the client that sent a queued or interrupting message, so its turn
renders for that client.

Revision ID: 67bb73a08fd4
Revises: 9d79084d7586
Create Date: 2026-12-14 16:34:33.971999

"""

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "67bb73a08fd4"
down_revision = "9d79084d7586"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("chat_input", sa.Column("origin", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("chat_input", "origin")
