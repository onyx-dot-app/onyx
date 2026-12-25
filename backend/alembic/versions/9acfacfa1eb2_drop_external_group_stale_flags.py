"""Drop the stale flags from external group membership and public groups.

Group sync uses last_seen_attempt_id since 4f5b64640f69, which also removed
the stale indexes. The ORM no longer selects either flag. Downgrade restores
the default for each row because the old flags no longer track sync state.
"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

revision = "9acfacfa1eb2"
down_revision = "7094ac90b32d"

_TABLES = ("user__external_user_group_id", "public_external_user_group")


def upgrade() -> None:
    def drop_flags() -> None:
        for table in _TABLES:
            op.drop_column(table, "stale")

    with_bounded_lock_wait(op.get_bind(), drop_flags, "Drop external group stale flags")


def downgrade() -> None:
    def restore_flags() -> None:
        for table in _TABLES:
            op.add_column(
                table,
                sa.Column(
                    "stale", sa.Boolean(), nullable=False, server_default="false"
                ),
            )

    with_bounded_lock_wait(
        op.get_bind(), restore_flags, "Restore external group stale flags"
    )
