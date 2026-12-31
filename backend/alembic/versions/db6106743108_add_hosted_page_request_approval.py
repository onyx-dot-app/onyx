"""add hosted page request approval

hosted_page_request_approval has one row for each user who approved the data
requests of a hosted page, with a digest of the list that the user approved.
A data request runs on the login of the user who has the page open, and only
after that user's approval of the page's list.

Its foreign keys wait for open transactions that wrote hosted_page and user,
so the table is created with a bounded lock wait.

Revision ID: db6106743108
Revises: c4e1f7a2b9d3
Create Date: 2026-12-31 10:30:00.000000

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "db6106743108"
down_revision = "c4e1f7a2b9d3"
branch_labels = None
depends_on = None


def _create_approval_table() -> None:
    op.create_table(
        "hosted_page_request_approval",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("artifact_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("list_hash", sa.String(), nullable=False),
        sa.Column(
            "approved_at",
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
        "ix_hosted_page_request_approval_artifact_id",
        "hosted_page_request_approval",
        ["artifact_id"],
    )


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        _create_approval_table,
        "Creating hosted_page_request_approval",
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_table("hosted_page_request_approval"),
        "Dropping hosted_page_request_approval",
    )
