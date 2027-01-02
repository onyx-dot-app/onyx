"""add hosted page comments

hosted_page_comment has one row for each comment on a hosted page. Its
foreign keys wait for open transactions that wrote hosted_page and user, so
the table is created with a bounded lock wait.

Revision ID: 9cf37d5db1ad
Revises: a7ecf3d2ecf0
Create Date: 2026-12-29 13:00:00.000000

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "9cf37d5db1ad"
down_revision = "a7ecf3d2ecf0"
branch_labels = None
depends_on = None


def _create_comment_table() -> None:
    op.create_table(
        "hosted_page_comment",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("artifact_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("author_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["artifact_id"],
            ["hosted_page.artifact_id"],
            name="hosted_page_comment_artifact_id_fkey",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(["author_user_id"], ["user.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["resolved_by_user_id"], ["user.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_hosted_page_comment_artifact_id_created_at",
        "hosted_page_comment",
        ["artifact_id", "created_at"],
    )
    op.create_index(
        "ix_hosted_page_comment_author_user_id",
        "hosted_page_comment",
        ["author_user_id"],
    )
    op.create_index(
        "ix_hosted_page_comment_resolved_by_user_id",
        "hosted_page_comment",
        ["resolved_by_user_id"],
        postgresql_where=sa.column("resolved_by_user_id").is_not(None),
    )


def _drop_comment_table() -> None:
    op.drop_table("hosted_page_comment")


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(), _create_comment_table, "Creating the hosted page comment table"
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(), _drop_comment_table, "Dropping the hosted page comment table"
    )
