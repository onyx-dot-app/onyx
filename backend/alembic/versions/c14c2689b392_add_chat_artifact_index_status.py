"""add chat_artifact index_status

Revision ID: c14c2689b392
Revises: 78852b5a0db6
Create Date: 2026-11-24 12:00:00.000000

Adds the search indexing state of each published file: chat_artifact
index_status (PENDING, INDEXED, FAILED or REMOVED) and index_attempts, and a
partial index of the PENDING rows, which the indexing beat reads. The files of
live chats start PENDING, so the beat also indexes the files published before
this revision; the files of deleted chats start REMOVED.

The whole upgrade runs in the schema's migration transaction. chat_artifact
holds one row per published chat file, so it is small. Chat file publishes,
renames and deletes, chat deletes and background artifact indexing write it.
The index is built
plainly, with no concurrent build, in milliseconds. Readers and writers of
chat_artifact wait until the schema's migration transaction commits. A short
lock timeout bounds the wait for the lock and fails the schema instead of
making other queries queue behind it. The downgrade sets the same lock
timeout.
"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "c14c2689b392"
down_revision = "78852b5a0db6"
branch_labels = None
depends_on = None

INDEX_NAME = "ix_chat_artifact_index_pending"
# Other queries on a table queue behind a waiting lock request, and the
# locks of earlier revisions in the transaction stay held. Keep it short.
LOCK_TIMEOUT = "5s"


def upgrade() -> None:
    op.execute(sa.text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'"))
    # Constant defaults: both additions change only the catalog.
    op.add_column(
        "chat_artifact",
        sa.Column(
            "index_status",
            sa.Enum(
                "PENDING",
                "INDEXED",
                "FAILED",
                "REMOVED",
                name="chatartifactindexstatus",
                native_enum=False,
            ),
            nullable=False,
            server_default="PENDING",
        ),
    )
    op.add_column(
        "chat_artifact",
        sa.Column(
            "index_attempts",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    # The files of deleted chats have no document to write.
    op.execute(
        "UPDATE chat_artifact SET index_status = 'REMOVED' "
        "FROM chat_session "
        "WHERE chat_session.id = chat_artifact.chat_session_id "
        "AND chat_session.deleted"
    )
    op.create_index(  # migration-design: allow blocking-index - chat_artifact is small per schema and written by chat file publishes, renames and deletes, chat deletes and background artifact indexing; the lock lasts until this schema's migration commits
        INDEX_NAME,
        "chat_artifact",
        ["id"],
        postgresql_where=sa.text("index_status = 'PENDING'"),
    )
    op.execute(sa.text("SET LOCAL lock_timeout = DEFAULT"))


def downgrade() -> None:
    op.execute(sa.text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'"))
    op.drop_index(INDEX_NAME, table_name="chat_artifact")
    op.drop_column("chat_artifact", "index_attempts")
    op.drop_column("chat_artifact", "index_status")
    op.execute(sa.text("SET LOCAL lock_timeout = DEFAULT"))
