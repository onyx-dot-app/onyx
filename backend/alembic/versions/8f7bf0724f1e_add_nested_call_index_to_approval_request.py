"""add nested_call_index to approval_request

The index of the call in a code mode program that waits for the request,
so a reloaded response shows the request's outcome on that call. NULL for
a direct call and for requests saved before this column.

A nullable column without a default changes only the catalog. The change
runs in with_bounded_lock_wait, so a long approval_request writer cannot
queue other chats behind the brief ACCESS EXCLUSIVE lock.

Revision ID: 8f7bf0724f1e
Revises: a4c7e1f93b20
Create Date: 2026-12-08 23:00:00.000000

"""

import sqlalchemy as sa

from alembic import op
from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "8f7bf0724f1e"
down_revision = "a4c7e1f93b20"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(
            "approval_request",
            sa.Column("nested_call_index", sa.Integer(), nullable=True),
        ),
        "Adding approval_request.nested_call_index",
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("approval_request", "nested_call_index"),
        "Dropping approval_request.nested_call_index",
    )
