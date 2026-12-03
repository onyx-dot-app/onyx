"""add chat_artifact user_id

Revision ID: 4d900adc4242
Revises: c828aae2888b
Create Date: 2026-11-23 12:00:00.000000

Adds chat_artifact.user_id, the owner of the artifact's chat, and an index
of each user's artifacts by latest publish, which the artifacts_list tool
reads. The upgrade fills it from the chat. An artifact of a chat without an
owner can never be listed: the upgrade deletes it with the file records of
its versions and their thumbnails. Their stored objects stay in the file
store.

The whole upgrade runs in the schema's migration transaction. chat_artifact
holds one row per published chat file, so it is small. Chat file publishes,
renames and deletes, chat deletes and background artifact indexing write it. The
foreign key is added valid, because its check reads only these rows, and the
index is built plainly, with no concurrent build, in milliseconds. Readers and
writers of chat_artifact, and writers of "user", wait until the schema's
migration transaction commits.

The upgrade and the downgrade run in with_bounded_lock_wait. All pending
revisions of a schema share one transaction, so the locks of earlier
revisions stay held while this revision waits for a lock. A short lock
timeout keeps other queries from queueing long behind that wait. A retry
rides out a transaction that holds a table for a few seconds, such as a
worker that a deploy has not stopped yet, instead of failing the schema. Each
attempt runs in a savepoint, so a retry starts from the state before the
revision.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait


# revision identifiers, used by Alembic.
revision = "4d900adc4242"
down_revision = "c828aae2888b"
branch_labels = None
depends_on = None

INDEX_NAME = "ix_chat_artifact_user_id_updated_at"
FK_NAME = "chat_artifact_user_id_fkey"


def upgrade() -> None:
    def add_user_id() -> None:
        op.add_column(
            "chat_artifact",
            sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=True),
        )
        op.execute(
            "UPDATE chat_artifact SET user_id = chat_session.user_id FROM "
            "chat_session WHERE chat_session.id = chat_artifact.chat_session_id"
        )
        # The version rows cascade from their file records; the artifacts go next.
        op.execute(
            "DELETE FROM file_record WHERE file_id IN ("
            "SELECT version.file_id FROM chat_artifact_version version "
            "JOIN chat_artifact artifact ON artifact.id = version.artifact_id "
            "WHERE artifact.user_id IS NULL "
            "UNION SELECT version.thumbnail_file_id "
            "FROM chat_artifact_version version "
            "JOIN chat_artifact artifact ON artifact.id = version.artifact_id "
            "WHERE artifact.user_id IS NULL "
            "AND version.thumbnail_file_id IS NOT NULL)"
        )
        op.execute("DELETE FROM chat_artifact WHERE user_id IS NULL")
        op.alter_column("chat_artifact", "user_id", nullable=False)
        op.create_foreign_key(  # migration-design: allow not-valid - chat_artifact is small per schema and written by chat file publishes, renames and deletes, chat deletes and background artifact indexing; the check reads its rows in this transaction
            FK_NAME,
            "chat_artifact",
            "user",
            ["user_id"],
            ["id"],
            ondelete="CASCADE",
        )
        op.create_index(  # migration-design: allow blocking-index - chat_artifact is small per schema and written by chat file publishes, renames and deletes, chat deletes and background artifact indexing; the lock lasts until this schema's migration commits
            INDEX_NAME,
            "chat_artifact",
            ["user_id", sa.text("updated_at DESC")],
        )

    with_bounded_lock_wait(op.get_bind(), add_user_id, "Adding chat_artifact.user_id")


def downgrade() -> None:
    def drop_user_id() -> None:
        op.drop_index(INDEX_NAME, table_name="chat_artifact")
        op.drop_constraint(FK_NAME, "chat_artifact", type_="foreignkey")
        op.drop_column("chat_artifact", "user_id")

    with_bounded_lock_wait(
        op.get_bind(), drop_user_id, "Dropping chat_artifact.user_id"
    )
