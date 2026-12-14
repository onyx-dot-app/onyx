"""widen capability report source column

The source column is a non-native enum without values_callable, so rows hold
member names (VARCHAR sized to the longest name when the table was created:
len("GOOGLE_CLOUD_STORAGE") == 20). JIRA_SERVICE_MANAGEMENT is 23 characters,
so widen the column to VARCHAR(50) to match connector.source and leave room for
future DocumentSource names.

Revision ID: a3e91c4f7b21
Revises: 6ab506e3279f
Create Date: 2026-12-11 17:05:00.000000

"""

import sqlalchemy as sa
from alembic import op

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "a3e91c4f7b21"
down_revision = "6ab506e3279f"
branch_labels = None
depends_on = None

_TABLE = "credential_capability_report"
_COLUMN = "source"
_OLD_LENGTH = 20
_NEW_LENGTH = 50


def upgrade() -> None:
    def widen_source() -> None:
        op.alter_column(
            _TABLE,
            _COLUMN,
            type_=sa.String(length=_NEW_LENGTH),
            existing_type=sa.String(length=_OLD_LENGTH),
            existing_nullable=False,
        )

    with_bounded_lock_wait(
        op.get_bind(),
        widen_source,
        f"Widening {_TABLE}.{_COLUMN} to VARCHAR({_NEW_LENGTH})",
    )


def downgrade() -> None:
    def narrow_source() -> None:
        op.execute(
            sa.text(
                f"DELETE FROM {_TABLE} WHERE length({_COLUMN}) > :old_length"
            ).bindparams(old_length=_OLD_LENGTH)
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
        narrow_source,
        f"Narrowing {_TABLE}.{_COLUMN} to VARCHAR({_OLD_LENGTH})",
    )
