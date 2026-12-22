"""personal index content workspace

A template with an admin content credential stores the workspace that the
credential reads (a Notion workspace, a Slack team), so a user pair whose
sign-in reads another workspace is refused. The column is nullable and no
row gets a value, so nothing changes for existing rows.

Index questions: (1) The connector table holds one row per connector, a few
thousand on the largest deployment. (2) Admins write connector rows. Adding a
nullable column with no default changes only the catalog, and
with_bounded_lock_wait limits the wait for the lock. (3) No index.

Revision ID: 76405c729a67
Revises: c2c668853dc5
Create Date: 2026-12-29 10:00:00.000000

"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "76405c729a67"
down_revision = "c2c668853dc5"
branch_labels = None
depends_on = None


def _add_column() -> None:
    op.add_column(
        "connector", sa.Column("content_workspace", sa.String(), nullable=True)
    )


def _drop_column() -> None:
    op.drop_column("connector", "content_workspace")


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(), _add_column, "Adding connector.content_workspace"
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(), _drop_column, "Dropping connector.content_workspace"
    )
