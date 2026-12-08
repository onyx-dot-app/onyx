"""action_approval.decision_reason

The Auto Approve Model's reason for a proxied request that it approved
(decided_via AUTO_MODEL). The decided_via column is an unbounded VARCHAR with
no CHECK, so the new value needs no change there.

Revision ID: 6472d205795d
Revises: d1254084c556
Create Date: 2026-12-07 17:47:01.778225

"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_catalog import column_names
from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait


# revision identifiers, used by Alembic.
revision = "6472d205795d"
down_revision = "d1254084c556"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if "decision_reason" in column_names(bind, "action_approval"):
        return
    with_bounded_lock_wait(
        bind,
        lambda: op.add_column(
            "action_approval",
            sa.Column("decision_reason", sa.String(), nullable=True),
        ),
        "Adding action_approval.decision_reason",
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("action_approval", "decision_reason"),
        "Dropping action_approval.decision_reason",
    )
