"""add chat artifact version published by

The user who published the version, with no foreign key: the id of a deleted
account stays. Null for the versions of earlier releases.

Revision ID: a7ecf3d2ecf0
Revises: 1177cfd3d10b
Create Date: 2026-12-29 14:20:00.000000
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "a7ecf3d2ecf0"
down_revision = "1177cfd3d10b"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(
            "chat_artifact_version",
            sa.Column("published_by", postgresql.UUID(as_uuid=True), nullable=True),
        ),
        "Adding published_by to chat_artifact_version",
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("chat_artifact_version", "published_by"),
        "Dropping published_by of chat_artifact_version",
    )
