"""widen capability report source column

The source column is a non-native enum without values_callable, so rows hold
member names (VARCHAR sized to the longest name at table creation).
JIRA_SERVICE_MANAGEMENT is longer than the names that sized it.

Revision ID: f3a9c7e21b84
Revises: 7ed1733e53b3
Create Date: 2026-12-11 07:00:00.000000

"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "f3a9c7e21b84"
down_revision = "7ed1733e53b3"
branch_labels = None
depends_on = None

_TABLE = "credential_capability_report"
_COLUMN = "source"
# len("jira_service_management")
_NEW_LENGTH = 23
# len("google_cloud_storage"), the longest name before this revision.
_OLD_LENGTH = 20


def upgrade() -> None:
    op.alter_column(
        _TABLE,
        _COLUMN,
        type_=sa.String(length=_NEW_LENGTH),
        existing_type=sa.String(length=_OLD_LENGTH),
        existing_nullable=False,
    )


def downgrade() -> None:
    # The older code does not know the new source; a plain Jira index is
    # closest to a Jira Service Management index.
    op.execute(
        sa.text(
            f"UPDATE {_TABLE} SET {_COLUMN} = 'jira' "
            f"WHERE {_COLUMN} = 'jira_service_management'"
        )
    )
    op.alter_column(
        _TABLE,
        _COLUMN,
        type_=sa.String(length=_OLD_LENGTH),
        existing_type=sa.String(length=_NEW_LENGTH),
        existing_nullable=False,
    )
