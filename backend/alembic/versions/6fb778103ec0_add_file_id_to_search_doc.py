"""add file_id to search_doc

Revision ID: 6fb778103ec0
Revises: a3f9c27e5b14
Create Date: 2026-12-03 09:24:14.633576

"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "6fb778103ec0"
down_revision = "a3f9c27e5b14"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("search_doc", sa.Column("file_id", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("search_doc", "file_id")
