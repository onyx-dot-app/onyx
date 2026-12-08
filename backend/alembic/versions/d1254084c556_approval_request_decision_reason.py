"""approval_request.decision_reason

The Auto Approve Model's reason for a call that it approved (decided_via
AUTO_MODEL). The decided_via column is a VARCHAR with no CHECK, and
AUTO_MODEL fits its length, so the new value needs no change there.

Revision ID: d1254084c556
Revises: d26d57de2b06
Create Date: 2026-12-07 17:41:36.500462

"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_catalog import column_names
from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait


# revision identifiers, used by Alembic.
revision = "d1254084c556"
down_revision = "d26d57de2b06"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if "decision_reason" in column_names(bind, "approval_request"):
        return
    with_bounded_lock_wait(
        bind,
        lambda: op.add_column(
            "approval_request",
            sa.Column("decision_reason", sa.String(), nullable=True),
        ),
        "Adding approval_request.decision_reason",
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("approval_request", "decision_reason"),
        "Dropping approval_request.decision_reason",
    )
