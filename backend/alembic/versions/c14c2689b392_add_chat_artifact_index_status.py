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
renames and deletes, chat deletes and background artifact indexing write it. The
index is built plainly, with no concurrent build, in milliseconds. Readers and
writers of chat_artifact wait until the schema's migration transaction
commits.

The upgrade and the downgrade run in with_bounded_lock_wait. All pending
revisions of a schema share one transaction, so the locks of earlier
revisions stay held while this revision waits for a lock. A short lock
timeout keeps other queries from queueing long behind that wait. A retry
rides out a transaction that holds the table for a few seconds, such as a
worker that a deploy has not stopped yet, instead of failing the schema. Each
attempt runs in a savepoint, so a retry starts from the state before the
revision.
"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait


# revision identifiers, used by Alembic.
revision = "c14c2689b392"
down_revision = "78852b5a0db6"
branch_labels = None
depends_on = None

INDEX_NAME = "ix_chat_artifact_index_pending"


def upgrade() -> None:
    def add_index_status() -> None:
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

    with_bounded_lock_wait(
        op.get_bind(), add_index_status, "Adding chat_artifact.index_status"
    )


def downgrade() -> None:
    def drop_index_status() -> None:
        op.drop_index(INDEX_NAME, table_name="chat_artifact")
        op.drop_column("chat_artifact", "index_attempts")
        op.drop_column("chat_artifact", "index_status")

    with_bounded_lock_wait(
        op.get_bind(), drop_index_status, "Dropping chat_artifact.index_status"
    )
