"""add marketplace push webhook

The GitHub push webhook of a marketplace: its GitHub id and its encrypted
secret. Rows that exist before this revision get null, which means no sync
on push.

Revision ID: f1274dc03a55
Revises: 0a34916268a7
Create Date: 2026-12-22 00:00:00.000000

"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "f1274dc03a55"
down_revision = "0a34916268a7"
branch_labels = None
depends_on = None


def _add() -> None:
    op.add_column(
        "plugin_marketplace", sa.Column("webhook_id", sa.BigInteger(), nullable=True)
    )
    op.add_column(
        "plugin_marketplace",
        sa.Column("webhook_secret", sa.LargeBinary(), nullable=True),
    )


def upgrade() -> None:
    with_bounded_lock_wait(op.get_bind(), _add, "Adding plugin_marketplace.webhook_id")


def _drop() -> None:
    op.drop_column("plugin_marketplace", "webhook_secret")
    op.drop_column("plugin_marketplace", "webhook_id")


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(), _drop, "Dropping plugin_marketplace.webhook_id"
    )
