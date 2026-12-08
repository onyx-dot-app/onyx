"""add library

Revision ID: ac494296dcae
Revises: 6ab506e3279f
Create Date: 2026-12-07 12:00:00.000000

The Library: every chat artifact moves into its owner's My Library, a drive
of folders, and outlives its chat.

- New tables: library_folder, library_grant, library_view, library_checkout
  and library_admin_action.
- chat_artifact gets its placement (folder_id, root_id), searchable, trash,
  quarantine, needs_acl_sync and source (CHAT or UPLOAD) columns. chat_session_id, user_id and path
  become nullable, and the chat and user foreign keys change from CASCADE to
  SET NULL, so a file stays when its chat or creator is deleted.
- chat_artifact_version gets the chat and user that wrote it, and
  content_sha256.

Backfill:
- Artifacts without a version are deleted. They are what an interrupted
  delete leaves, and they have no files.
- Each user with artifacts gets a My Library root, whose id is
  md5('library_root:' || user_id)::uuid, as db/library.py makes it.
- An artifact of a soft-deleted chat (chat_session.deleted), which old code
  hid, goes into its owner's root already in the Trash, under its effective
  name: trashed_at = now(), trash_root_id = itself, no VM path, REMOVED from
  the search index. The user can restore it, and the trash purge deletes it
  after 30 days. adopt_unplaced_files does the same for the unplaced rows
  of deleted chats.
- Every other artifact is placed in its owner's root under its effective
  name only when that name is unique among them in the root, ignoring case
  (the first by created_at, id). The other rows stay unplaced, and the
  indexing beat places them with a free " (n)" name
  (db/library.py:adopt_unplaced_files).
- A version's chat and creator are its artifact's chat and user, which
  matches today's access.

Locks: chat_artifact and chat_artifact_version hold a few thousand rows for
each tenant. Chat file publishes, renames and deletes, chat deletes and the
artifact indexing beat write them. The foreign keys are added valid and the
indexes are built plainly, in milliseconds. The new foreign keys also take
short SHARE ROW EXCLUSIVE locks on "user", chat_session and user_group.
Readers and writers of the artifact tables wait until the schema's migration
transaction commits. The whole upgrade runs in with_bounded_lock_wait, which
keeps each lock wait short and retries from a savepoint after a lock timeout.
The revision runs once per tenant schema, and no build is concurrent.

The downgrade deletes the files whose chat or creator is gone (old code
needs both), gives trashed files the path /library/<id>, and drops the
folders, grants, views and checkouts. Trashed files come back as normal
files. Stored objects of deleted file records stay in the file store.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait


# revision identifiers, used by Alembic.
revision = "ac494296dcae"
down_revision = "6ab506e3279f"
branch_labels = None
depends_on = None

_ROOT_ID = "md5('library_root:' || {user_id}::text)::uuid"

_DELETE_VERSIONLESS_ARTIFACTS = """
DELETE FROM chat_artifact artifact
WHERE NOT EXISTS (
    SELECT 1 FROM chat_artifact_version version
    WHERE version.artifact_id = artifact.id
)
"""

_INSERT_ROOTS = f"""
INSERT INTO library_folder
    (id, root_id, parent_id, ancestor_ids, owner_user_id, name, created_by_user_id)
SELECT DISTINCT
    {_ROOT_ID.format(user_id="user_id")},
    {_ROOT_ID.format(user_id="user_id")},
    NULL::uuid,
    '{{}}'::uuid[],
    user_id,
    'My Library',
    user_id
FROM chat_artifact
"""

# The effective name is the one that every read used before: a rename's
# name, else the newest available version's file name, else the newest
# version's file id. Only the artifacts that are not placed yet.
_EFFECTIVE_NAMES = """
    SELECT
        artifact.id,
        artifact.user_id,
        artifact.chat_session_id,
        coalesce(artifact.name, available.display_name, newest.file_id) AS name
    FROM chat_artifact artifact
    LEFT JOIN LATERAL (
        SELECT record.display_name
        FROM chat_artifact_version version
        JOIN file_record record ON record.file_id = version.file_id
        WHERE version.artifact_id = artifact.id
          AND record.file_origin = 'CHAT_ARTIFACT'
          AND record.file_size IS DISTINCT FROM -1
        ORDER BY version.version DESC
        LIMIT 1
    ) available ON true
    LEFT JOIN LATERAL (
        SELECT version.file_id
        FROM chat_artifact_version version
        WHERE version.artifact_id = artifact.id
        ORDER BY version.version DESC
        LIMIT 1
    ) newest ON true
    WHERE artifact.folder_id IS NULL
"""

_TRASH_FILES_OF_DELETED_CHATS = f"""
WITH effective AS ({_EFFECTIVE_NAMES})
UPDATE chat_artifact artifact
SET folder_id = {_ROOT_ID.format(user_id="effective.user_id")},
    root_id = {_ROOT_ID.format(user_id="effective.user_id")},
    name = effective.name,
    trashed_at = now(),
    trash_root_id = artifact.id,
    path = NULL,
    index_status = 'REMOVED',
    index_attempts = 0
FROM effective
JOIN chat_session chat ON chat.id = effective.chat_session_id
WHERE effective.id = artifact.id AND chat.deleted
"""

_PLACE_UNIQUE_NAMES = f"""
WITH effective AS ({_EFFECTIVE_NAMES}), ranked AS (
    SELECT
        effective.id,
        effective.user_id,
        effective.name,
        row_number() OVER (
            PARTITION BY effective.user_id, lower(effective.name)
            ORDER BY artifact.created_at, artifact.id
        ) AS rank
    FROM effective
    JOIN chat_artifact artifact ON artifact.id = effective.id
)
UPDATE chat_artifact artifact
SET folder_id = {_ROOT_ID.format(user_id="ranked.user_id")},
    root_id = {_ROOT_ID.format(user_id="ranked.user_id")},
    name = ranked.name
FROM ranked
WHERE ranked.id = artifact.id AND ranked.rank = 1
"""

_BACKFILL_VERSION_PROVENANCE = """
UPDATE chat_artifact_version version
SET chat_session_id = artifact.chat_session_id,
    created_by_user_id = artifact.user_id
FROM chat_artifact artifact
WHERE artifact.id = version.artifact_id
"""


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    ]


def _create_tables() -> None:
    op.create_table(
        "library_folder",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("root_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "parent_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("library_folder.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column(
            "ancestor_ids",
            postgresql.ARRAY(postgresql.UUID(as_uuid=True)),
            nullable=False,
            server_default="{}",
        ),
        sa.Column(
            "owner_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("user.id"),
            nullable=True,
        ),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("searchable", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("trashed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("trash_root_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("quarantined_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_by_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("user.id", ondelete="SET NULL"),
            nullable=True,
        ),
        *_timestamps(),
    )
    op.create_index(
        "ix_library_folder_parent_id_name",
        "library_folder",
        ["parent_id", sa.text("lower(name)")],
        unique=True,
        postgresql_where=sa.text("trashed_at IS NULL"),
    )
    op.create_index("ix_library_folder_parent_id", "library_folder", ["parent_id"])
    op.create_index(
        "ix_library_folder_owner_user_id",
        "library_folder",
        ["owner_user_id"],
        unique=True,
        postgresql_where=sa.text("owner_user_id IS NOT NULL"),
    )
    op.create_index(
        "ix_library_folder_ancestor_ids",
        "library_folder",
        ["ancestor_ids"],
        postgresql_using="gin",
    )
    op.create_index(
        "ix_library_folder_root_id_trashed_at",
        "library_folder",
        ["root_id", "trashed_at"],
        postgresql_where=sa.text("trashed_at IS NOT NULL"),
    )

    op.create_table(
        "library_grant",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "file_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("chat_artifact.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column(
            "folder_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("library_folder.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("principal_kind", sa.String(length=5), nullable=False),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("user.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column(
            "user_group_id",
            sa.Integer(),
            sa.ForeignKey("user_group.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("role", sa.String(length=4), nullable=False),
        sa.Column(
            "created_by_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("user.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_library_grant_target_principal",
        "library_grant",
        [
            sa.text("coalesce(file_id::text, folder_id::text)"),
            "principal_kind",
            sa.text("coalesce(user_id::text, user_group_id::text, '')"),
        ],
        unique=True,
    )
    op.create_index("ix_library_grant_user_id", "library_grant", ["user_id"])
    op.create_index(
        "ix_library_grant_user_group_id", "library_grant", ["user_group_id"]
    )
    op.create_index(
        "ix_library_grant_folder_id",
        "library_grant",
        ["folder_id"],
        postgresql_where=sa.text("folder_id IS NOT NULL"),
    )
    op.create_index(
        "ix_library_grant_file_id",
        "library_grant",
        ["file_id"],
        postgresql_where=sa.text("file_id IS NOT NULL"),
    )

    op.create_table(
        "library_view",
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("user.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "file_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("chat_artifact.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "last_opened_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_library_view_user_id_last_opened_at",
        "library_view",
        ["user_id", sa.text("last_opened_at DESC")],
    )
    op.create_index(
        "ix_library_view_file_id_last_opened_at",
        "library_view",
        ["file_id", sa.text("last_opened_at DESC")],
    )

    op.create_table(
        "library_checkout",
        sa.Column(
            "chat_session_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("chat_session.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("vm_path", sa.Text(), primary_key=True),
        sa.Column(
            "file_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("chat_artifact.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("base_version", sa.Integer(), nullable=False),
    )
    op.create_index("ix_library_checkout_file_id", "library_checkout", ["file_id"])

    op.create_table(
        "library_admin_action",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "actor_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("user.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("target_kind", sa.String(), nullable=False),
        sa.Column("target_id", sa.Text(), nullable=True),
        sa.Column("details", postgresql.JSONB(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_library_admin_action_created_at",
        "library_admin_action",
        [sa.text("created_at DESC")],
    )
    op.create_index(
        "ix_library_admin_action_actor_user_id",
        "library_admin_action",
        ["actor_user_id"],
    )


def _add_artifact_columns() -> None:
    op.add_column(
        "chat_artifact",
        sa.Column("folder_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "chat_artifact",
        sa.Column("root_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "chat_artifact",
        sa.Column("searchable", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.add_column(
        "chat_artifact",
        sa.Column("trashed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "chat_artifact",
        sa.Column("trash_root_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "chat_artifact",
        sa.Column("quarantined_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "chat_artifact",
        sa.Column(
            "needs_acl_sync",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "chat_artifact",
        sa.Column(
            "source",
            sa.Enum("CHAT", "UPLOAD", name="libraryfilesource", native_enum=False),
            nullable=False,
            server_default="CHAT",
        ),
    )
    op.add_column(
        "chat_artifact_version",
        sa.Column("chat_session_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "chat_artifact_version",
        sa.Column("created_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "chat_artifact_version",
        sa.Column("content_sha256", sa.String(length=64), nullable=True),
    )
    for column in ("chat_session_id", "user_id", "path"):
        op.alter_column("chat_artifact", column, nullable=True)


def _backfill() -> None:
    op.execute(_DELETE_VERSIONLESS_ARTIFACTS)
    # REMOVED meant "its chat is deleted". Such a file goes to the Trash
    # below, REMOVED again; any other file is indexed again.
    op.execute(
        "UPDATE chat_artifact SET index_status = 'PENDING', index_attempts = 0 "
        "WHERE index_status = 'REMOVED'"
    )
    op.execute(
        _INSERT_ROOTS
    )  # migration-determinism: allow (one root per existing owner, id from md5 of the user id)
    op.execute(_TRASH_FILES_OF_DELETED_CHATS)
    op.execute(_PLACE_UNIQUE_NAMES)
    op.execute(_BACKFILL_VERSION_PROVENANCE)


def _finish_artifact_constraints() -> None:
    op.drop_constraint(
        "chat_artifact_chat_session_id_fkey", "chat_artifact", type_="foreignkey"
    )
    op.create_foreign_key(  # migration-design: allow not-valid - chat_artifact holds a few thousand rows per schema, written by chat file publishes, renames and deletes, chat deletes and the artifact indexing beat; the check reads its rows in this transaction
        "chat_artifact_chat_session_id_fkey",
        "chat_artifact",
        "chat_session",
        ["chat_session_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.drop_constraint(
        "chat_artifact_user_id_fkey", "chat_artifact", type_="foreignkey"
    )
    op.create_foreign_key(  # migration-design: allow not-valid - chat_artifact holds a few thousand rows per schema, written by chat file publishes, renames and deletes, chat deletes and the artifact indexing beat; the check reads its rows in this transaction
        "chat_artifact_user_id_fkey",
        "chat_artifact",
        "user",
        ["user_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(  # migration-design: allow not-valid - chat_artifact holds a few thousand rows per schema, written by chat file publishes, renames and deletes, chat deletes and the artifact indexing beat; the check reads its rows in this transaction
        "chat_artifact_folder_id_fkey",
        "chat_artifact",
        "library_folder",
        ["folder_id"],
        ["id"],
    )
    op.create_foreign_key(  # migration-design: allow not-valid - chat_artifact_version holds a few thousand rows per schema, written by chat file publishes and deletes; the check reads its rows in this transaction
        "chat_artifact_version_chat_session_id_fkey",
        "chat_artifact_version",
        "chat_session",
        ["chat_session_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(  # migration-design: allow not-valid - chat_artifact_version holds a few thousand rows per schema, written by chat file publishes and deletes; the check reads its rows in this transaction
        "chat_artifact_version_created_by_user_id_fkey",
        "chat_artifact_version",
        "user",
        ["created_by_user_id"],
        ["id"],
        ondelete="SET NULL",
    )


def _create_artifact_indexes() -> None:
    op.create_index(  # migration-design: allow blocking-index - chat_artifact holds a few thousand rows per schema, written by chat file publishes, renames and deletes, chat deletes and the artifact indexing beat; the lock lasts until this schema's migration commits
        "ix_chat_artifact_folder_id_name",
        "chat_artifact",
        ["folder_id", sa.text("lower(name)")],
        unique=True,
        postgresql_where=sa.text("trashed_at IS NULL"),
    )
    op.create_index(  # migration-design: allow blocking-index - chat_artifact holds a few thousand rows per schema, written by chat file publishes, renames and deletes, chat deletes and the artifact indexing beat; the lock lasts until this schema's migration commits
        "ix_chat_artifact_folder_id", "chat_artifact", ["folder_id"]
    )
    op.create_index(  # migration-design: allow blocking-index - chat_artifact holds a few thousand rows per schema, written by chat file publishes, renames and deletes, chat deletes and the artifact indexing beat; the lock lasts until this schema's migration commits
        "ix_chat_artifact_unplaced",
        "chat_artifact",
        ["id"],
        postgresql_where=sa.text("folder_id IS NULL"),
    )
    op.create_index(  # migration-design: allow blocking-index - chat_artifact holds a few thousand rows per schema, written by chat file publishes, renames and deletes, chat deletes and the artifact indexing beat; the lock lasts until this schema's migration commits
        "ix_chat_artifact_root_id_updated_at",
        "chat_artifact",
        ["root_id", sa.text("updated_at DESC")],
    )
    op.create_index(  # migration-design: allow blocking-index - chat_artifact holds a few thousand rows per schema, written by chat file publishes, renames and deletes, chat deletes and the artifact indexing beat; the lock lasts until this schema's migration commits
        "ix_chat_artifact_root_id_trashed_at",
        "chat_artifact",
        ["root_id", "trashed_at"],
        postgresql_where=sa.text("trashed_at IS NOT NULL"),
    )
    op.create_index(  # migration-design: allow blocking-index - chat_artifact holds a few thousand rows per schema, written by chat file publishes, renames and deletes, chat deletes and the artifact indexing beat; the lock lasts until this schema's migration commits
        "ix_chat_artifact_needs_acl_sync",
        "chat_artifact",
        ["id"],
        postgresql_where=sa.text("needs_acl_sync"),
    )
    op.drop_index("ix_chat_artifact_user_id_updated_at", table_name="chat_artifact")
    op.create_index(  # migration-design: allow blocking-index - chat_artifact holds a few thousand rows per schema, written by chat file publishes, renames and deletes, chat deletes and the artifact indexing beat; the lock lasts until this schema's migration commits
        "ix_chat_artifact_user_id", "chat_artifact", ["user_id"]
    )
    op.create_index(  # migration-design: allow blocking-index - chat_artifact_version holds a few thousand rows per schema, written by chat file publishes and deletes; the lock lasts until this schema's migration commits
        "ix_chat_artifact_version_chat_session_id",
        "chat_artifact_version",
        ["chat_session_id"],
        postgresql_where=sa.text("chat_session_id IS NOT NULL"),
    )
    op.create_index(  # migration-design: allow blocking-index - chat_artifact_version holds a few thousand rows per schema, written by chat file publishes and deletes; the lock lasts until this schema's migration commits
        "ix_chat_artifact_version_created_by_user_id_created_at",
        "chat_artifact_version",
        ["created_by_user_id", sa.text("created_at DESC")],
    )


def upgrade() -> None:
    def add_library() -> None:
        _create_tables()
        _add_artifact_columns()
        _backfill()
        _finish_artifact_constraints()
        _create_artifact_indexes()

    with_bounded_lock_wait(op.get_bind(), add_library, "Adding the Library")


# Old code needs a chat, a user and an absolute VM path on every artifact.
_ORPHANED = "artifact.chat_session_id IS NULL OR artifact.user_id IS NULL"
_DELETE_ORPHANED_FILE_RECORDS = f"""
DELETE FROM file_record WHERE file_id IN (
    SELECT linked.file_id
    FROM chat_artifact artifact
    JOIN chat_artifact_version version ON version.artifact_id = artifact.id
    CROSS JOIN LATERAL (
        VALUES (version.file_id), (version.thumbnail_file_id), (version.preview_file_id)
    ) AS linked(file_id)
    WHERE ({_ORPHANED}) AND linked.file_id IS NOT NULL
)
"""


def downgrade() -> None:
    def drop_library() -> None:
        op.execute(_DELETE_ORPHANED_FILE_RECORDS)
        op.execute(f"DELETE FROM chat_artifact artifact WHERE {_ORPHANED}")
        op.execute(
            "UPDATE chat_artifact SET path = '/library/' || id::text WHERE path IS NULL"
        )

        op.drop_index(
            "ix_chat_artifact_version_created_by_user_id_created_at",
            table_name="chat_artifact_version",
        )
        op.drop_index(
            "ix_chat_artifact_version_chat_session_id",
            table_name="chat_artifact_version",
        )
        op.drop_index("ix_chat_artifact_user_id", table_name="chat_artifact")
        op.create_index(
            "ix_chat_artifact_user_id_updated_at",
            "chat_artifact",
            ["user_id", sa.text("updated_at DESC")],
        )
        for index in (
            "ix_chat_artifact_needs_acl_sync",
            "ix_chat_artifact_root_id_trashed_at",
            "ix_chat_artifact_root_id_updated_at",
            "ix_chat_artifact_unplaced",
            "ix_chat_artifact_folder_id",
            "ix_chat_artifact_folder_id_name",
        ):
            op.drop_index(index, table_name="chat_artifact")

        op.drop_constraint(
            "chat_artifact_version_created_by_user_id_fkey",
            "chat_artifact_version",
            type_="foreignkey",
        )
        op.drop_constraint(
            "chat_artifact_version_chat_session_id_fkey",
            "chat_artifact_version",
            type_="foreignkey",
        )
        op.drop_constraint(
            "chat_artifact_folder_id_fkey", "chat_artifact", type_="foreignkey"
        )
        op.drop_constraint(
            "chat_artifact_user_id_fkey", "chat_artifact", type_="foreignkey"
        )
        op.create_foreign_key(
            "chat_artifact_user_id_fkey",
            "chat_artifact",
            "user",
            ["user_id"],
            ["id"],
            ondelete="CASCADE",
        )
        op.drop_constraint(
            "chat_artifact_chat_session_id_fkey", "chat_artifact", type_="foreignkey"
        )
        op.create_foreign_key(
            "chat_artifact_chat_session_id_fkey",
            "chat_artifact",
            "chat_session",
            ["chat_session_id"],
            ["id"],
            ondelete="CASCADE",
        )
        for column in ("chat_session_id", "user_id", "path"):
            op.alter_column("chat_artifact", column, nullable=False)

        for column in ("content_sha256", "created_by_user_id", "chat_session_id"):
            op.drop_column("chat_artifact_version", column)
        for column in (
            "source",
            "needs_acl_sync",
            "quarantined_at",
            "trash_root_id",
            "trashed_at",
            "searchable",
            "root_id",
            "folder_id",
        ):
            op.drop_column("chat_artifact", column)

        for table in (
            "library_admin_action",
            "library_checkout",
            "library_view",
            "library_grant",
            "library_folder",
        ):
            op.drop_table(table)

    with_bounded_lock_wait(op.get_bind(), drop_library, "Dropping the Library")
