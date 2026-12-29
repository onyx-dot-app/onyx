"""add hosted page shares

hosted_page__user and hosted_page__user_group hold the shares of a hosted
page. Their foreign keys wait for open transactions that wrote hosted_page,
user and user_group, so the tables are created with a bounded lock wait.

Revision ID: 9337b914208c
Revises: ad8a38a83d40
Create Date: 2026-12-29 12:00:00.000000

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "9337b914208c"
down_revision = "ad8a38a83d40"
branch_labels = None
depends_on = None


def _artifact_id_column() -> sa.Column:
    return sa.Column("artifact_id", postgresql.UUID(as_uuid=True), nullable=False)


def _role_column() -> sa.Column:
    return sa.Column(
        "role",
        sa.Enum("VIEWER", "COMMENTER", "EDITOR", native_enum=False, length=20),
        nullable=False,
    )


def _created_at_column() -> sa.Column:
    return sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        server_default=sa.text("now()"),
        nullable=False,
    )


def _page_foreign_key() -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["artifact_id"], ["hosted_page.artifact_id"], ondelete="CASCADE"
    )


def _create_share_tables() -> None:
    op.create_table(
        "hosted_page__user",
        _artifact_id_column(),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        _role_column(),
        _created_at_column(),
        _page_foreign_key(),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("artifact_id", "user_id"),
    )
    op.create_index("ix_hosted_page__user_user_id", "hosted_page__user", ["user_id"])
    op.create_table(
        "hosted_page__user_group",
        _artifact_id_column(),
        sa.Column("user_group_id", sa.Integer(), nullable=False),
        _role_column(),
        _created_at_column(),
        _page_foreign_key(),
        sa.ForeignKeyConstraint(
            ["user_group_id"], ["user_group.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("artifact_id", "user_group_id"),
    )
    op.create_index(
        "ix_hosted_page__user_group_user_group_id",
        "hosted_page__user_group",
        ["user_group_id"],
    )


def _drop_share_tables() -> None:
    op.drop_table("hosted_page__user_group")
    op.drop_table("hosted_page__user")


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(), _create_share_tables, "Creating the hosted page share tables"
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(), _drop_share_tables, "Dropping the hosted page share tables"
    )
