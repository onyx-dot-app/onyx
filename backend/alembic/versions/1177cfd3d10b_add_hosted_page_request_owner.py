"""add hosted page request owner

hosted_page_request records the owner whose login a data request was approved
for. A request with another owner, or with none, does not run until the page's
owner turns it on. An existing request gets the owner of its page.

Revision ID: 1177cfd3d10b
Revises: c50b8b1f191e
Create Date: 2026-12-29 15:30:00.000000

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "1177cfd3d10b"
down_revision = "c50b8b1f191e"
branch_labels = None
depends_on = None

hosted_page_request = sa.table(
    "hosted_page_request",
    sa.column("artifact_id", postgresql.UUID(as_uuid=True)),
    sa.column("owner_id", postgresql.UUID(as_uuid=True)),
)
chat_artifact = sa.table(
    "chat_artifact",
    sa.column("id", postgresql.UUID(as_uuid=True)),
    sa.column("user_id", postgresql.UUID(as_uuid=True)),
)


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(
            "hosted_page_request",
            sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=True),
        ),
        "Adding hosted_page_request.owner_id",
    )
    op.execute(
        sa.update(hosted_page_request).values(
            owner_id=sa.select(chat_artifact.c.user_id)
            .where(chat_artifact.c.id == hosted_page_request.c.artifact_id)
            .scalar_subquery()
        )
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("hosted_page_request", "owner_id"),
        "Dropping hosted_page_request.owner_id",
    )
