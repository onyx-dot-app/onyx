"""add preview_file_id to chat files

Revision ID: a4253e609025
Revises: ce6d912380d7
Create Date: 2026-11-25 14:08:25.022232

Adds `preview_file_id` to chat_artifact_version and user_file: the file record
of the PDF that the sandbox VM makes of a PowerPoint or Word file, for its
preview. Each column links one file record, unique, and a delete of that
record clears the link.

Also indexes user_file.file_id, not unique: several user files can share one
file, and the preview finds the file's user file by it.

The whole upgrade runs in the schema's migration transaction. Both tables
are small on any deployment. chat_artifact_version holds one row per
published chat file. user_file holds one row per file that a user uploads to
a chat or project, so it grows with uploads, not with connector documents.
Chat file publishes, renames and preview links write chat_artifact_version.
User uploads, project changes, preview links and background user file
processing write user_file. The foreign key checks read only these rows, so
the upgrade adds the foreign keys valid. It builds the unique constraints and
the file_id index plainly, with no concurrent build, in milliseconds. Readers
and writers of both tables, and writers of file_record, wait until the
schema's migration transaction commits. A short lock timeout bounds the wait
for each lock and fails the schema instead of making other queries queue
behind it.

A downgrade drops the columns and the file_id index, with the same lock
timeout. The preview PDFs stay in the file store with no link, and no delete
removes them.
"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "a4253e609025"
down_revision = "ce6d912380d7"
branch_labels = None
depends_on = None

# Other queries on a table queue behind a waiting lock request, and the
# locks of earlier revisions in the transaction stay held. Keep it short.
LOCK_TIMEOUT = "5s"
TABLES = ("chat_artifact_version", "user_file")
FILE_ID_INDEX = "ix_user_file_file_id"


def upgrade() -> None:
    op.execute(sa.text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'"))
    for table in TABLES:
        op.add_column(table, sa.Column("preview_file_id", sa.String(), nullable=True))
        op.create_foreign_key(  # migration-design: allow not-valid - chat_artifact_version and user_file are small per schema and written by chat file publishes, preview links, user uploads, project changes and background user file processing; the check reads their rows in this transaction
            f"{table}_preview_file_id_fkey",
            table,
            "file_record",
            ["preview_file_id"],
            ["file_id"],
            ondelete="SET NULL",
        )
        op.create_unique_constraint(  # migration-design: allow blocking-index - chat_artifact_version and user_file are small per schema and written by chat file publishes, preview links, user uploads, project changes and background user file processing; the lock lasts until this schema's migration commits
            f"{table}_preview_file_id_key", table, ["preview_file_id"]
        )
    op.create_index(  # migration-design: allow blocking-index - user_file is small per schema and written by user uploads, project changes, preview links and background user file processing; the lock lasts until this schema's migration commits
        FILE_ID_INDEX, "user_file", ["file_id"]
    )
    op.execute(sa.text("SET LOCAL lock_timeout = DEFAULT"))


def downgrade() -> None:
    op.execute(sa.text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'"))
    op.drop_index(FILE_ID_INDEX, table_name="user_file")
    for table in TABLES:
        op.drop_column(table, "preview_file_id")
    op.execute(sa.text("SET LOCAL lock_timeout = DEFAULT"))
