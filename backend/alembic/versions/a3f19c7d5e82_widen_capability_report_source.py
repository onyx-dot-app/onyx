"""widen credential_capability_report.source

df90f43d9ab2 sized the column from the DocumentSource enum at that time
(VARCHAR(20)). Newer members, such as JIRA_SERVICE_MANAGEMENT, are longer.

Revision ID: a3f19c7d5e82
Revises: 60e708be4c35
Create Date: 2026-12-19 10:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "a3f19c7d5e82"
down_revision = "60e708be4c35"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "credential_capability_report",
        "source",
        type_=sa.String(length=64),
        existing_type=sa.String(length=20),
        existing_nullable=False,
    )


def downgrade() -> None:
    op.alter_column(
        "credential_capability_report",
        "source",
        type_=sa.String(length=20),
        existing_type=sa.String(length=64),
        existing_nullable=False,
    )
