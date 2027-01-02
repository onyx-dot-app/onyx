"""Widen the capability report source for Jira Service Management.

Revision ID: 2581aab16592
Revises: b7d1e4a92c36
"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

revision = "2581aab16592"
down_revision = "b7d1e4a92c36"
branch_labels = None
depends_on = None

_TABLE = "credential_capability_report"


def upgrade() -> None:
    # The original migration uses the current enum. Older installations used
    # GOOGLE_CLOUD_STORAGE (20) as the longest source name.
    def widen_source() -> None:
        op.alter_column(
            _TABLE,
            "source",
            type_=sa.String(23),
            existing_type=sa.String(20),
            existing_nullable=False,
        )

    with_bounded_lock_wait(op.get_bind(), widen_source, f"Widening {_TABLE}.source")


def downgrade() -> None:
    # Keep the wider column so a rollback preserves reports for longer names.
    pass
