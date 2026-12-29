"""add hosted page retention

hosted_page records when a person last opened the page and when its owner was
warned that the page will be deleted.

Revision ID: ad8a38a83d40
Revises: 9101e8e07fae
Create Date: 2026-12-28 20:40:00.000000

"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "ad8a38a83d40"
down_revision = "9101e8e07fae"
branch_labels = None
depends_on = None

_COLUMNS = ("last_opened_at", "expiry_warned_at")


def _add_columns() -> None:
    for column in _COLUMNS:
        op.add_column(
            "hosted_page",
            sa.Column(column, sa.DateTime(timezone=True), nullable=True),
        )


def _drop_columns() -> None:
    for column in _COLUMNS:
        op.drop_column("hosted_page", column)


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(), _add_columns, "Adding the hosted_page retention columns"
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(), _drop_columns, "Dropping the hosted_page retention columns"
    )
