"""widen credential capability report source for jira_service_management

``credential_capability_report.source`` is a non-native DocumentSource enum.
Those columns store the member name. ``JIRA_SERVICE_MANAGEMENT`` is 23
characters. A database that created the column when the longest name was 20
cannot store the new name until the column is widened.

Other DocumentSource columns are already unbounded or wider than 23.

Revision ID: a1c8e4b27f90
Revises: 6df789784adb
Create Date: 2026-12-26 18:00:00.000000

"""

import re

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_catalog import column_types
from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "a1c8e4b27f90"
down_revision = "6df789784adb"
branch_labels = None
depends_on = None

_TABLE = "credential_capability_report"
_COLUMN = "source"
# len("GOOGLE_CLOUD_STORAGE")
_OLD_LENGTH = 20
# len("JIRA_SERVICE_MANAGEMENT")
_NEW_LENGTH = 23
_VARCHAR_LENGTH = re.compile(r"character varying\((\d+)\)")


def _source_length() -> int | None:
    type_name = column_types(op.get_bind(), _TABLE).get(_COLUMN)
    if type_name is None:
        raise RuntimeError(f"{_TABLE}.{_COLUMN} is missing")
    match = _VARCHAR_LENGTH.fullmatch(type_name)
    return int(match.group(1)) if match else None


def upgrade() -> None:
    length = _source_length()
    if length is None or length >= _NEW_LENGTH:
        return
    bind = op.get_bind()
    with_bounded_lock_wait(
        bind,
        lambda: op.alter_column(
            _TABLE,
            _COLUMN,
            type_=sa.String(length=_NEW_LENGTH),
            existing_type=sa.String(length=length),
            existing_nullable=False,
        ),
        f"Widen {_TABLE}.{_COLUMN} for JIRA_SERVICE_MANAGEMENT",
    )


def downgrade() -> None:
    # Rows store the enum member name, not the lowercase value.
    op.execute(
        sa.text(f"DELETE FROM {_TABLE} WHERE {_COLUMN} = 'JIRA_SERVICE_MANAGEMENT'")
    )
    length = _source_length()
    if length is None or length <= _OLD_LENGTH:
        return
    bind = op.get_bind()
    with_bounded_lock_wait(
        bind,
        lambda: op.alter_column(
            _TABLE,
            _COLUMN,
            type_=sa.String(length=_OLD_LENGTH),
            existing_type=sa.String(length=length),
            existing_nullable=False,
        ),
        f"Narrow {_TABLE}.{_COLUMN} after removing JIRA_SERVICE_MANAGEMENT",
    )
