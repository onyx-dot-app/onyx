"""Drop the legacy user role and curator flag.

Revision c71a18ea7d07 copied curator access to group manager memberships.
Removing both ORM mappings stops implicit reads and writes. Downgrade
restores the columns with NULL roles and false curator flags.
"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

revision = "7094ac90b32d"
down_revision = "bcace6e80f4e"


def upgrade() -> None:
    def drop_roles() -> None:
        op.drop_column("user", "role")
        op.drop_column("user__user_group", "is_curator")

    with_bounded_lock_wait(op.get_bind(), drop_roles, "Drop legacy user roles")


def downgrade() -> None:
    def restore_roles() -> None:
        op.add_column("user", sa.Column("role", sa.String(14), nullable=True))
        op.add_column(
            "user__user_group",
            sa.Column(
                "is_curator", sa.Boolean(), nullable=False, server_default="false"
            ),
        )

    with_bounded_lock_wait(op.get_bind(), restore_roles, "Restore legacy user roles")
