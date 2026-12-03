"""allow a disconnected integration connection

A user who disconnects from a custom app whose old organization values would
connect them again keeps a row with the status `disconnected`.

The constraint is replaced valid in the migration transaction, through
with_bounded_lock_wait. integration_connection is small: one row for each user
who connects to an integration, plus one organization row for each
integration. Sign-in, disconnect and token refresh write to it, and they wait
only for the short scan.

Revision ID: c50ffc79d188
Revises: 6fb778103ec0
Create Date: 2026-11-20 00:26:10.230427

"""

from alembic import op

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait


# revision identifiers, used by Alembic.
revision = "c50ffc79d188"
down_revision = "6fb778103ec0"
branch_labels = None
depends_on = None

_TABLE = "integration_connection"
_CONSTRAINT = "ck_integration_connection_status"


def _replace_status_check(statuses: tuple[str, ...]) -> None:
    values = ", ".join(f"'{status}'" for status in statuses)

    def change() -> None:
        op.drop_constraint(_CONSTRAINT, _TABLE, type_="check")
        op.create_check_constraint(  # migration-design: allow not-valid - integration_connection has one row per connected user and integration, written by sign-in, disconnect and token refresh
            _CONSTRAINT, _TABLE, f"status IN ({values})"
        )

    with_bounded_lock_wait(op.get_bind(), change, f"Replacing {_TABLE}.{_CONSTRAINT}")


def upgrade() -> None:
    _replace_status_check(("connected", "needs_reconnect", "disconnected"))


def downgrade() -> None:
    op.execute(f"DELETE FROM {_TABLE} WHERE status = 'disconnected'")
    _replace_status_check(("connected", "needs_reconnect"))
