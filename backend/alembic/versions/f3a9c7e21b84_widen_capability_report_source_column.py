"""widen capability report source column

The source column is a non-native enum without values_callable, so rows hold
member names (VARCHAR sized to the longest name at table creation).
JIRA_SERVICE_MANAGEMENT is longer than the names that sized it.

The upgrade and the downgrade run in with_bounded_lock_wait. It keeps each
lock wait short while the deployment holds locks from earlier revisions.

Revision ID: f3a9c7e21b84
Revises: 7ed1733e53b3
Create Date: 2026-12-11 07:00:00.000000

"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait


# revision identifiers, used by Alembic.
revision = "f3a9c7e21b84"
down_revision = "7ed1733e53b3"
branch_labels = None
depends_on = None

_TABLE = "credential_capability_report"
_COLUMN = "source"
# len("JIRA_SERVICE_MANAGEMENT")
_NEW_LENGTH = 23
# len("GOOGLE_CLOUD_STORAGE"), the longest name before this revision.
_OLD_LENGTH = 20


def _widen_source() -> None:
    op.alter_column(
        _TABLE,
        _COLUMN,
        type_=sa.String(length=_NEW_LENGTH),
        existing_type=sa.String(length=_OLD_LENGTH),
        existing_nullable=False,
    )


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(), _widen_source, "Widening credential_capability_report.source"
    )


def _narrow_source() -> None:
    # The older code does not know the new source; a plain Jira index is
    # closest to a Jira Service Management index.
    op.execute(
        sa.text(
            f"UPDATE {_TABLE} SET {_COLUMN} = 'JIRA' "
            f"WHERE {_COLUMN} = 'JIRA_SERVICE_MANAGEMENT'"
        )
    )
    op.alter_column(
        _TABLE,
        _COLUMN,
        type_=sa.String(length=_OLD_LENGTH),
        existing_type=sa.String(length=_NEW_LENGTH),
        existing_nullable=False,
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(), _narrow_source, "Narrowing credential_capability_report.source"
    )
