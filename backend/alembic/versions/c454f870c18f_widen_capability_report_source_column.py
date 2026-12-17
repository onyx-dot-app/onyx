"""widen capability report source column

The source column is a non-native enum without values_callable, so rows hold
member names (VARCHAR sized to the longest name). JIRA_SERVICE_MANAGEMENT is
longer than the names that sized it.

Revision ID: c454f870c18f
Revises: c7e3dabc835a
Create Date: 2026-11-15 04:26:07.%f

"""

import sqlalchemy as sa
from alembic import op

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait


# revision identifiers, used by Alembic.
revision = "c454f870c18f"
down_revision = "c7e3dabc835a"
branch_labels = None
depends_on = None

_TABLE = "credential_capability_report"
_COLUMN = "source"
# len("JIRA_SERVICE_MANAGEMENT")
_NEW_LENGTH = 23
# len("GOOGLE_CLOUD_STORAGE"), the longest name before this revision.
_OLD_LENGTH = 20


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.alter_column(
            _TABLE,
            _COLUMN,
            type_=sa.String(length=_NEW_LENGTH),
            existing_type=sa.String(length=_OLD_LENGTH),
            existing_nullable=False,
        ),
        "Widening credential_capability_report.source",
    )


def downgrade() -> None:
    def shrink_source() -> None:
        # The older code does not know the new source; JSM issues are Jira issues.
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

    with_bounded_lock_wait(
        op.get_bind(),
        shrink_source,
        "Narrowing credential_capability_report.source",
    )
