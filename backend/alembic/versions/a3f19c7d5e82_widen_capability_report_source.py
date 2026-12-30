"""widen credential_capability_report.source

df90f43d9ab2 sized the column from the DocumentSource enum at that time
(VARCHAR(20)). Newer members, such as JIRA_SERVICE_MANAGEMENT, are longer.

Revision ID: a3f19c7d5e82
Revises: c7483751bdac
Create Date: 2026-12-19 10:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "a3f19c7d5e82"
down_revision = "c7483751bdac"
branch_labels = None
depends_on = None


def _widen_source() -> None:
    op.alter_column(
        "credential_capability_report",
        "source",
        type_=sa.String(length=64),
        existing_type=sa.String(length=20),
        existing_nullable=False,
    )


def _narrow_source() -> None:
    op.alter_column(
        "credential_capability_report",
        "source",
        type_=sa.String(length=20),
        existing_type=sa.String(length=64),
        existing_nullable=False,
    )


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(), _widen_source, "Widening credential_capability_report.source"
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(), _narrow_source, "Narrowing credential_capability_report.source"
    )
