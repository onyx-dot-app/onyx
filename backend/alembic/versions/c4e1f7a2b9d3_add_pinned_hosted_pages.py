"""add pinned hosted pages

user__pinned_hosted_page has one row for each hosted page that a user pinned
to their sidebar. Its foreign keys wait for open transactions that wrote
hosted_page and user, so the table is created with a bounded lock wait.

chat_session.pinned_at is when the owner pinned the chat to their sidebar.
NULL is a chat that is not pinned, so the column has no default and adding it
does not rewrite the table.

Revision ID: c4e1f7a2b9d3
Revises: 9cf37d5db1ad
Create Date: 2026-12-29 14:00:00.000000

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "c4e1f7a2b9d3"
down_revision = "9cf37d5db1ad"
branch_labels = None
depends_on = None


def _create_pin_table() -> None:
    op.create_table(
        "user__pinned_hosted_page",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("artifact_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["artifact_id"], ["hosted_page.artifact_id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("user_id", "artifact_id"),
    )
    op.create_index(
        "ix_user__pinned_hosted_page_artifact_id",
        "user__pinned_hosted_page",
        ["artifact_id"],
    )


def _drop_pin_table() -> None:
    op.drop_table("user__pinned_hosted_page")


def _add_chat_pin_column() -> None:
    op.add_column(
        "chat_session",
        sa.Column("pinned_at", sa.DateTime(timezone=True), nullable=True),
    )


def _drop_chat_pin_column() -> None:
    op.drop_column("chat_session", "pinned_at")


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(), _create_pin_table, "Creating the pinned hosted page table"
    )
    with_bounded_lock_wait(
        op.get_bind(), _add_chat_pin_column, "Adding chat_session.pinned_at"
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(), _drop_chat_pin_column, "Dropping chat_session.pinned_at"
    )
    with_bounded_lock_wait(
        op.get_bind(), _drop_pin_table, "Dropping the pinned hosted page table"
    )
