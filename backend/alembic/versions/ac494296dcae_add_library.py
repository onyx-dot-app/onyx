"""add library

Revision ID: ac494296dcae
Revises: 19193600e40c
Create Date: 2026-12-07 12:00:00.000000

The Library: every chat artifact moves into its owner's My Library, a drive
of folders, and outlives its chat.

- New tables: library_folder and library_checkout.
- chat_artifact gets its placement (folder_id, root_id), searchable and
  source (CHAT or UPLOAD). chat_session_id, user_id and path become
  nullable, and the chat and user foreign keys change from CASCADE to SET
  NULL, so a file stays when its chat or creator is deleted.
- chat_artifact_version gets the chat and user that wrote it, and
  content_sha256.

Backfill: artifacts without a version (what an interrupted delete leaves)
are deleted. Each user with artifacts gets a My Library root, whose id is
md5('library_root:' || user_id)::uuid, as db/library.py makes it. Each
artifact is placed in its owner's root under its effective name when that
name is the first of its case-insensitive name in the root (by created_at,
id); the indexing beat places the rest under a free " (n)" name
(db/library.py:adopt_unplaced_files). An artifact of a soft-deleted chat,
which old code REMOVED from the search index, becomes PENDING. A version's
chat and creator are its artifact's.

Locks: chat_artifact and chat_artifact_version hold a few thousand rows per
tenant, so the foreign keys are added valid and the indexes are built
plainly, in milliseconds, inside with_bounded_lock_wait.

The downgrade deletes the files whose chat or creator is gone (old code
needs both) and gives files without a VM path the path /library/<id>.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait


# revision identifiers, used by Alembic.
revision = "ac494296dcae"
down_revision = "19193600e40c"
branch_labels = None
depends_on = None

_UUID = postgresql.UUID(as_uuid=True)
_ROOT_ID = "md5('library_root:' || {user_id}::text)::uuid"

_BACKFILL = [
    """
DELETE FROM chat_artifact artifact WHERE NOT EXISTS (
    SELECT 1 FROM chat_artifact_version version WHERE version.artifact_id = artifact.id
)
""",
    "UPDATE chat_artifact SET index_status = 'PENDING', index_attempts = 0 "
    "WHERE index_status = 'REMOVED'",
    f"""
INSERT INTO library_folder
    (id, root_id, parent_id, ancestor_ids, owner_user_id, name, created_by_user_id)
SELECT DISTINCT {_ROOT_ID.format(user_id="user_id")}, {_ROOT_ID.format(user_id="user_id")},
    NULL::uuid, '{{}}'::uuid[], user_id, 'My Library', user_id
FROM chat_artifact
""",
    # The effective name: a rename's name, else the newest available
    # version's file name, else the newest version's file id.
    f"""
WITH ranked AS (
    SELECT artifact.id, artifact.user_id, named.name, row_number() OVER (
        PARTITION BY artifact.user_id, lower(named.name)
        ORDER BY artifact.created_at, artifact.id
    ) AS rank
    FROM chat_artifact artifact
    CROSS JOIN LATERAL (
        SELECT coalesce(artifact.name, (
            SELECT record.display_name
            FROM chat_artifact_version version
            JOIN file_record record ON record.file_id = version.file_id
            WHERE version.artifact_id = artifact.id
              AND record.file_origin = 'CHAT_ARTIFACT'
              AND record.file_size IS DISTINCT FROM -1
            ORDER BY version.version DESC LIMIT 1
        ), (
            SELECT version.file_id FROM chat_artifact_version version
            WHERE version.artifact_id = artifact.id
            ORDER BY version.version DESC LIMIT 1
        )) AS name
    ) named
)
UPDATE chat_artifact artifact
SET folder_id = {_ROOT_ID.format(user_id="ranked.user_id")},
    root_id = {_ROOT_ID.format(user_id="ranked.user_id")},
    name = ranked.name
FROM ranked
WHERE ranked.id = artifact.id AND ranked.rank = 1
""",
    """
UPDATE chat_artifact_version version
SET chat_session_id = artifact.chat_session_id, created_by_user_id = artifact.user_id
FROM chat_artifact artifact
WHERE artifact.id = version.artifact_id
""",
]


def _now(name: str) -> sa.Column:
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def _create_tables() -> None:
    op.create_table(
        "library_folder",
        sa.Column("id", _UUID, primary_key=True),
        sa.Column("root_id", _UUID, nullable=False),
        sa.Column(
            "parent_id", _UUID, sa.ForeignKey("library_folder.id", ondelete="CASCADE")
        ),
        sa.Column(
            "ancestor_ids", postgresql.ARRAY(_UUID), nullable=False, server_default="{}"
        ),
        sa.Column("owner_user_id", _UUID, sa.ForeignKey("user.id")),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("searchable", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_by_user_id", _UUID, sa.ForeignKey("user.id", ondelete="SET NULL")
        ),
        _now("created_at"),
        _now("updated_at"),
    )
    op.create_index(
        "ix_library_folder_parent_id_name",
        "library_folder",
        ["parent_id", sa.text("lower(name)")],
        unique=True,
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
    op.create_table(
        "library_checkout",
        sa.Column(
            "chat_session_id",
            _UUID,
            sa.ForeignKey("chat_session.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("vm_path", sa.Text(), primary_key=True),
        sa.Column(
            "file_id",
            _UUID,
            sa.ForeignKey("chat_artifact.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("base_version", sa.Integer(), nullable=False),
    )
    op.create_index("ix_library_checkout_file_id", "library_checkout", ["file_id"])


def _add_columns() -> None:
    for column in (
        sa.Column("folder_id", _UUID),
        sa.Column("root_id", _UUID),
        sa.Column("searchable", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "source",
            sa.Enum("CHAT", "UPLOAD", name="libraryfilesource", native_enum=False),
            nullable=False,
            server_default="CHAT",
        ),
    ):
        op.add_column("chat_artifact", column)
    for column in (
        sa.Column("chat_session_id", _UUID),
        sa.Column("created_by_user_id", _UUID),
        sa.Column("content_sha256", sa.String(length=64)),
    ):
        op.add_column("chat_artifact_version", column)
    for name in ("chat_session_id", "user_id", "path"):
        op.alter_column("chat_artifact", name, nullable=True)


def _add_foreign_keys() -> None:
    for name in ("chat_session_id", "user_id"):
        op.drop_constraint(
            f"chat_artifact_{name}_fkey", "chat_artifact", type_="foreignkey"
        )
    op.create_foreign_key(  # migration-design: allow not-valid - chat_artifact holds a few thousand rows per schema, written by chat file publishes, renames and deletes, chat deletes and the artifact indexing beat; the check reads its rows in this transaction
        "chat_artifact_chat_session_id_fkey",
        "chat_artifact",
        "chat_session",
        ["chat_session_id"],
        ["id"],
        ondelete="SET NULL",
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


def _create_indexes() -> None:
    op.drop_index("ix_chat_artifact_user_id_updated_at", table_name="chat_artifact")
    op.create_index(  # migration-design: allow blocking-index - chat_artifact holds a few thousand rows per schema, written by chat file publishes, renames and deletes, chat deletes and the artifact indexing beat; the lock lasts until this schema's migration commits
        "ix_chat_artifact_folder_id_name",
        "chat_artifact",
        ["folder_id", sa.text("lower(name)")],
        unique=True,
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
        _add_columns()
        for statement in _BACKFILL:
            op.execute(
                statement
            )  # migration-determinism: allow (one root per existing owner, id from md5 of the user id)
        _add_foreign_keys()
        _create_indexes()

    with_bounded_lock_wait(op.get_bind(), add_library, "Adding the Library")


# Old code needs a chat, a user and an absolute VM path on every artifact.
_ORPHANED = "artifact.chat_session_id IS NULL OR artifact.user_id IS NULL"


def downgrade() -> None:
    def drop_library() -> None:
        op.execute(
            f"""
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
        )
        op.execute(f"DELETE FROM chat_artifact artifact WHERE {_ORPHANED}")
        op.execute(
            "UPDATE chat_artifact SET path = '/library/' || id::text WHERE path IS NULL"
        )
        for index, table in (
            (
                "ix_chat_artifact_version_created_by_user_id_created_at",
                "chat_artifact_version",
            ),
            ("ix_chat_artifact_version_chat_session_id", "chat_artifact_version"),
            ("ix_chat_artifact_user_id", "chat_artifact"),
            ("ix_chat_artifact_root_id_updated_at", "chat_artifact"),
            ("ix_chat_artifact_unplaced", "chat_artifact"),
            ("ix_chat_artifact_folder_id", "chat_artifact"),
            ("ix_chat_artifact_folder_id_name", "chat_artifact"),
        ):
            op.drop_index(index, table_name=table)
        op.create_index(
            "ix_chat_artifact_user_id_updated_at",
            "chat_artifact",
            ["user_id", sa.text("updated_at DESC")],
        )
        for name, table in (
            ("chat_artifact_version_created_by_user_id_fkey", "chat_artifact_version"),
            ("chat_artifact_version_chat_session_id_fkey", "chat_artifact_version"),
            ("chat_artifact_folder_id_fkey", "chat_artifact"),
            ("chat_artifact_user_id_fkey", "chat_artifact"),
            ("chat_artifact_chat_session_id_fkey", "chat_artifact"),
        ):
            op.drop_constraint(name, table, type_="foreignkey")
        op.create_foreign_key(
            "chat_artifact_user_id_fkey",
            "chat_artifact",
            "user",
            ["user_id"],
            ["id"],
            ondelete="CASCADE",
        )
        op.create_foreign_key(
            "chat_artifact_chat_session_id_fkey",
            "chat_artifact",
            "chat_session",
            ["chat_session_id"],
            ["id"],
            ondelete="CASCADE",
        )
        for name in ("chat_session_id", "user_id", "path"):
            op.alter_column("chat_artifact", name, nullable=False)
        for name in ("content_sha256", "created_by_user_id", "chat_session_id"):
            op.drop_column("chat_artifact_version", name)
        for name in ("source", "searchable", "root_id", "folder_id"):
            op.drop_column("chat_artifact", name)
        op.drop_table("library_checkout")
        op.drop_table("library_folder")

    with_bounded_lock_wait(op.get_bind(), drop_library, "Dropping the Library")
