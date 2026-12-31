"""add scheduled task page

scheduled_task.page_id is the hosted page that an automation refreshes. It has
no foreign key: the id stays when the page is gone, which is what pauses the
automation. scheduled_task_run.page_id is the page that the automation named
when the run started, and scheduled_task_run.published_page_version is the
version of that page that the run published. All three are null for an
automation without a page and for the rows of earlier versions, which keep
their behavior.

Revision ID: 6f10c49a9fcd
Revises: 9337b914208c
Create Date: 2026-12-29 11:40:00.000000

ADD COLUMN of a nullable column with no default rewrites no row. Each add runs
with a short lock_timeout and retries, so task and run updates do not queue
long behind a waiting ALTER TABLE.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "6f10c49a9fcd"
down_revision = "9337b914208c"
branch_labels = None
depends_on = None


def _add_run_columns() -> None:
    op.add_column(
        "scheduled_task_run",
        sa.Column("page_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "scheduled_task_run",
        sa.Column("published_page_version", sa.Integer(), nullable=True),
    )


def _drop_run_columns() -> None:
    op.drop_column("scheduled_task_run", "published_page_version")
    op.drop_column("scheduled_task_run", "page_id")


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(
            "scheduled_task",
            sa.Column("page_id", postgresql.UUID(as_uuid=True), nullable=True),
        ),
        "Adding page_id to scheduled_task",
    )
    with_bounded_lock_wait(
        op.get_bind(),
        _add_run_columns,
        "Adding the page columns to scheduled_task_run",
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        _drop_run_columns,
        "Dropping the page columns of scheduled_task_run",
    )
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("scheduled_task", "page_id"),
        "Dropping page_id of scheduled_task",
    )
