"""add marketplace push webhook

The foreign key is added valid. plugin_marketplace holds one row per user who
uploads and one per added repository, thousands at most. Syncs and users who
manage plugins write to it, and the check of an all-NULL column stops them for
an instant. It runs once per tenant schema, with bounded lock waits.

Revision ID: f1274dc03a55
Revises: c4e8a1f2d9b3
Create Date: 2026-12-22 00:00:00.000000

"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "f1274dc03a55"
down_revision = "c4e8a1f2d9b3"
branch_labels = None
depends_on = None

WEBHOOK_USER_FK = "fk_plugin_marketplace_webhook_user"


def _add() -> None:
    op.add_column("plugin_marketplace", sa.Column("webhook_id", sa.BigInteger()))
    op.add_column("plugin_marketplace", sa.Column("webhook_secret", sa.LargeBinary()))
    for column in (
        "webhook_created_at",
        "webhook_reached_at",
        "webhook_pushed_at",
    ):
        op.add_column(
            "plugin_marketplace", sa.Column(column, sa.DateTime(timezone=True))
        )
    op.add_column(  # migration-design: allow not-valid - plugin_marketplace holds one row per user and per added repository, thousands at most, written by syncs and users; the new column is all NULL
        "plugin_marketplace",
        sa.Column(
            "webhook_user_id",
            sa.UUID(),
            sa.ForeignKey("user.id", ondelete="SET NULL", name=WEBHOOK_USER_FK),
        ),
    )


def _drop() -> None:
    for column in (
        "webhook_user_id",
        "webhook_pushed_at",
        "webhook_reached_at",
        "webhook_created_at",
        "webhook_secret",
        "webhook_id",
    ):
        op.drop_column("plugin_marketplace", column)


def upgrade() -> None:
    with_bounded_lock_wait(op.get_bind(), _add, "Adding marketplace webhook columns")


def downgrade() -> None:
    with_bounded_lock_wait(op.get_bind(), _drop, "Dropping marketplace webhook columns")
