"""add marketplace push webhook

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
    op.add_column("plugin_marketplace", sa.Column("webhook_id", sa.BigInteger()))
    op.add_column("plugin_marketplace", sa.Column("webhook_secret", sa.LargeBinary()))


def _drop() -> None:
    op.drop_column("plugin_marketplace", "webhook_secret")
    op.drop_column("plugin_marketplace", "webhook_id")


def upgrade() -> None:
    with_bounded_lock_wait(op.get_bind(), _add, "Adding marketplace webhook columns")


def downgrade() -> None:
    with_bounded_lock_wait(op.get_bind(), _drop, "Dropping marketplace webhook columns")
