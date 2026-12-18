"""add sandbox archive cleanup

Revision ID: e19cab7cca18
Revises: 60e708be4c35
Create Date: 2026-12-17 00:00:00.000000

"""

import sqlalchemy as sa

from alembic import op
from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "e19cab7cca18"
down_revision = "60e708be4c35"
branch_labels = None
depends_on = None

_TABLES = (
    "sandbox_archive_cleanup",
    "sandbox_purge_request",
    "sandbox_session_cleanup",
)


def upgrade() -> None:
    op.create_table(
        "sandbox_archive_cleanup",
        sa.Column("file_id", sa.String(), primary_key=True),
        sa.Column(
            "delete_after", sa.DateTime(timezone=True), nullable=False, index=True
        ),
        sa.Column("session_id", sa.UUID(), nullable=True),
    )
    op.create_table(
        "sandbox_purge_request",
        sa.Column("sandbox_id", sa.UUID(), primary_key=True),
        sa.Column(
            "purge_after", sa.DateTime(timezone=True), nullable=False, index=True
        ),
    )
    op.create_table(
        "sandbox_session_cleanup",
        sa.Column("session_id", sa.UUID(), primary_key=True),
        sa.Column(
            "resolve_after", sa.DateTime(timezone=True), nullable=False, index=True
        ),
    )


def downgrade() -> None:
    bind = op.get_bind()

    def drop_if_empty() -> None:
        # The lock stops a delete from writing a row after the check and
        # before the drop, until the migration commits.
        bind.execute(sa.text(f"LOCK TABLE {', '.join(_TABLES)} IN EXCLUSIVE MODE"))
        # The rows are committed deletes of user data that no earlier release
        # knows about, so dropping them would leave that data behind.
        pending = [
            table
            for table in _TABLES
            if bind.execute(sa.text(f"SELECT EXISTS (SELECT 1 FROM {table})")).scalar()  # noqa: S608
        ]
        if pending:
            raise RuntimeError(
                f"Pending sandbox cleanup work in {', '.join(pending)}. Let the "
                "clean_up_sandbox_archives task empty these tables before the "
                "downgrade. To give up this work and leave the data in the file "
                "store, delete the rows by hand."
            )
        for table in reversed(_TABLES):
            op.drop_table(table)

    with_bounded_lock_wait(bind, drop_if_empty, "Dropping the sandbox cleanup tables")
