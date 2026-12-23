"""add the Library

Library folders, views, checkouts and chat files, and the Library columns of
chat_artifact and chat_artifact_version (with the change of a co-editing save). A file outlives its chat: its chat,
owner and path become nullable, and their foreign keys ON DELETE SET NULL.

The schema changes run in the migration transaction, in with_bounded_lock_wait.
Then the migration commits and, on an AUTOCOMMIT connection, builds the
chat_artifact and chat_artifact_version indexes CONCURRENTLY, sends the existing
chat files back to the chat artifact indexing beat, and validates the new
constraints. Before the Library, search indexed every chat file; the beat's
pickup removes the document of a file outside the Library. While the Library
is on, the beat moves the chat files into their owners' My files and indexes
them again (library_backfill.py).
(1) The two tables hold one row per chat file and per saved version: millions
on the largest deployment. (2) Chat file publishes, uploads, renames and
restores write them, and a user notices a blocked chat. (3) The migration runs
once per tenant schema, and a concurrent build waits for the older
transactions of every schema. A retry after the commit skips the schema
changes and repeats only the idempotent second part.

When chat_artifact is empty, as in a new tenant schema, there is nothing to
send to the beat: the indexes are built plainly and the constraints validated in the
migration transaction. (1) The plain build runs only when chat_artifact has no
rows, so chat_artifact_version (its child) has none either. (2) With no rows,
the build holds its locks for milliseconds. (3) It does not wait for the
transactions of other schemas, as a concurrent build does.

Revision ID: 1bb6db1c0cfa
Revises: bcace6e80f4e
Create Date: 2026-12-18 12:00:00.000000

"""

import logging
import time

import asyncpg.exceptions
import psycopg2.errors
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import DBAPIError

from onyx.db.engine.migration_catalog import table_exists, table_is_empty
from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait
from onyx.file_store.file_store import PresignableFileStore, get_default_file_store

# revision identifiers, used by Alembic.
revision = "1bb6db1c0cfa"
down_revision = "bcace6e80f4e"
branch_labels = None
depends_on = None

logger = logging.getLogger("alembic.runtime.migration")

_UUID = postgresql.UUID(as_uuid=True)

CHECKOUT_GENERATION_SEQUENCE = "library_checkout_generation_seq"

# The chat_artifact foreign keys that change from CASCADE to SET NULL.
_ARTIFACT_FKS = (
    ("chat_artifact_chat_session_id_fkey", "chat_session_id", "chat_session"),
    ("chat_artifact_user_id_fkey", "user_id", "user"),
)
_VERSION_FKS = (
    ("chat_artifact_version_chat_session_id_fkey", "chat_session_id", "chat_session"),
    ("chat_artifact_version_created_by_user_id_fkey", "created_by_user_id", "user"),
    ("chat_artifact_version_on_behalf_of_user_id_fkey", "on_behalf_of_user_id", "user"),
    (
        "chat_artifact_version_change_chat_session_id_fkey",
        "change_chat_session_id",
        "chat_session",
    ),
)
# The change columns of chat_artifact_version that are not foreign keys.
_CHANGE_COLUMNS = (
    ("change_status", sa.String(length=32)),
    ("change_format_name", sa.String()),
    ("change_base_version", sa.Integer()),
    ("change_merged_over_version", sa.Integer()),
    ("change_purpose", sa.Text()),
    ("change_units", postgresql.JSONB()),
    ("change_units_total", sa.Integer()),
)
_CHANGE_CHECK = "ck_chat_artifact_version_change"
# Added NOT VALID, validated after the commit.
_NOT_VALID_CONSTRAINTS = (
    ("chat_artifact", "chat_artifact_folder_id_fkey"),
    *(("chat_artifact", name) for name, _, _ in _ARTIFACT_FKS),
    *(("chat_artifact_version", name) for name, _, _ in _VERSION_FKS),
    ("chat_artifact_version", _CHANGE_CHECK),
)

LOCK_TIMEOUT = "60s"
MAX_ATTEMPTS = 10
RETRY_DELAY_SEC = 5

# The chat files that one statement sends back to the indexing beat.
REINDEX_BATCH_SIZE = 1000
_INDEXES = (
    (
        "uq_chat_artifact_folder_name",
        "CREATE UNIQUE INDEX CONCURRENTLY {name} ON {schema}.chat_artifact "
        "(folder_id, lower(name))",
    ),
    (
        "ix_chat_artifact_ancestor_ids",
        "CREATE INDEX CONCURRENTLY {name} ON {schema}.chat_artifact "
        "USING gin (ancestor_ids)",
    ),
    (
        "ix_chat_artifact_version_chat_session_id",
        "CREATE INDEX CONCURRENTLY {name} ON {schema}.chat_artifact_version "
        "(chat_session_id)",
    ),
    # Recent: the versions a user saved.
    (
        "ix_chat_artifact_version_created_by_user_id_created_at",
        "CREATE INDEX CONCURRENTLY {name} ON {schema}.chat_artifact_version "
        "(created_by_user_id, created_at DESC)",
    ),
    # The SET NULL of a user delete.
    (
        "ix_chat_artifact_version_on_behalf_of_user_id",
        "CREATE INDEX CONCURRENTLY {name} ON {schema}.chat_artifact_version "
        "(on_behalf_of_user_id) WHERE on_behalf_of_user_id IS NOT NULL",
    ),
    # The SET NULL of a chat delete.
    (
        "ix_chat_artifact_version_change_chat_session_id",
        "CREATE INDEX CONCURRENTLY {name} ON {schema}.chat_artifact_version "
        "(change_chat_session_id) WHERE change_chat_session_id IS NOT NULL",
    ),
    # The lists of a user's files, newest change first.
    (
        "ix_chat_artifact_root_id_updated_at",
        "CREATE INDEX CONCURRENTLY {name} ON {schema}.chat_artifact "
        "(root_id, updated_at DESC)",
    ),
    # The chat files that the indexing beat moves into the Library, oldest first.
    (
        "ix_chat_artifact_chat_file_created_at",
        "CREATE INDEX CONCURRENTLY {name} ON {schema}.chat_artifact "
        "(created_at, id) WHERE root_id IS NULL AND user_id IS NOT NULL",
    ),
)

# The files the old schema cannot hold (no chat, no owner or no path), and the
# file records of their versions that no kept version uses. 'artifact_text_' is
# a frozen copy of onyx.file_store.constants.ARTIFACT_TEXT_FILE_PREFIX.
_DOOMED_FILES = """
WITH doomed AS (
    SELECT id FROM chat_artifact
    WHERE path IS NULL OR chat_session_id IS NULL OR user_id IS NULL
), versions AS (
    SELECT version.artifact_id IN (SELECT id FROM doomed) AS is_doomed,
        version.file_id, version.thumbnail_file_id, version.preview_file_id
    FROM chat_artifact_version version
), files AS (
    SELECT is_doomed, file_id FROM versions
    UNION ALL SELECT is_doomed, thumbnail_file_id FROM versions
    UNION ALL SELECT is_doomed, preview_file_id FROM versions
    UNION ALL SELECT is_doomed, 'artifact_text_' || file_id FROM versions
), doomed_files AS (
    SELECT file_id FROM files WHERE is_doomed AND file_id IS NOT NULL
    EXCEPT
    SELECT file_id FROM files WHERE NOT is_doomed AND file_id IS NOT NULL
)
"""


# One function, so that a reader sees all the steps in sequence.
def upgrade() -> None:  # noqa: C901
    bind = op.get_bind()
    schema: str = bind.execute(sa.text("SELECT current_schema()")).scalar_one()
    quoted_schema = bind.dialect.identifier_preparer.quote_identifier(schema)

    # ---- Add the Library schema. A retry after the commit skips this step.
    # with_bounded_lock_wait takes a callable that it can retry in a savepoint.
    def add_library_schema() -> None:
        # ---- Add the folder and view tables.
        op.create_table(
            "library_folder",
            sa.Column("id", _UUID, nullable=False),
            sa.Column("root_id", _UUID, nullable=False),
            sa.Column("parent_id", _UUID, nullable=True),
            sa.Column(
                "ancestor_ids",
                postgresql.ARRAY(_UUID),
                nullable=False,
                server_default="{}",
            ),
            sa.Column("owner_user_id", _UUID, nullable=True),
            sa.Column("project_id", sa.Integer(), nullable=True),
            sa.Column("name", sa.Text(), nullable=False),
            sa.Column(
                "searchable",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("true"),
            ),
            sa.Column("created_by_user_id", _UUID, nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.PrimaryKeyConstraint("id"),
            sa.ForeignKeyConstraint(
                ["parent_id"], ["library_folder.id"], ondelete="CASCADE"
            ),
            sa.ForeignKeyConstraint(["owner_user_id"], ["user.id"]),
            sa.ForeignKeyConstraint(["project_id"], ["user_project.id"]),
            sa.ForeignKeyConstraint(
                ["created_by_user_id"], ["user.id"], ondelete="SET NULL"
            ),
            sa.CheckConstraint(
                "(parent_id IS NULL AND num_nonnulls(owner_user_id, project_id) = 1) "
                "OR (parent_id IS NOT NULL AND owner_user_id IS NULL "
                "AND project_id IS NULL)",
                name="ck_library_folder_root_owner",
            ),
            sa.CheckConstraint(
                "(parent_id IS NULL) = (root_id = id)",
                name="ck_library_folder_root_id",
            ),
            sa.CheckConstraint(
                "cardinality(ancestor_ids) <= 64", name="ck_library_folder_depth"
            ),
        )
        op.create_index(
            "uq_library_folder_owner_root",
            "library_folder",
            ["owner_user_id"],
            unique=True,
            postgresql_where=sa.text("owner_user_id IS NOT NULL"),
        )
        op.create_index(
            "uq_library_folder_parent_name",
            "library_folder",
            ["parent_id", sa.text("lower(name)")],
            unique=True,
        )
        op.create_index(
            "ix_library_folder_ancestor_ids",
            "library_folder",
            ["ancestor_ids"],
            postgresql_using="gin",
        )

        op.create_table(
            "library_view",
            sa.Column("user_id", _UUID, nullable=False),
            sa.Column("file_id", _UUID, nullable=False),
            sa.Column(
                "last_opened_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.PrimaryKeyConstraint("user_id", "file_id"),
            sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(
                ["file_id"], ["chat_artifact.id"], ondelete="CASCADE"
            ),
        )
        op.create_index("ix_library_view_file_id", "library_view", ["file_id"])

        # ---- Add the Library columns of chat_artifact. A file outlives its
        # chat, its owner and its path.
        op.add_column("chat_artifact", sa.Column("folder_id", _UUID, nullable=True))
        op.add_column("chat_artifact", sa.Column("root_id", _UUID, nullable=True))
        op.add_column(
            "chat_artifact",
            sa.Column(
                "ancestor_ids",
                postgresql.ARRAY(_UUID),
                nullable=False,
                server_default="{}",
            ),
        )
        op.add_column(
            "chat_artifact",
            sa.Column(
                "searchable",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("true"),
            ),
        )
        op.create_foreign_key(
            "chat_artifact_folder_id_fkey",
            "chat_artifact",
            "library_folder",
            ["folder_id"],
            ["id"],
            ondelete="SET NULL",
            postgresql_not_valid=True,
        )
        op.alter_column(
            "chat_artifact", "chat_session_id", existing_type=_UUID, nullable=True
        )
        op.alter_column("chat_artifact", "user_id", existing_type=_UUID, nullable=True)
        op.alter_column("chat_artifact", "path", existing_type=sa.Text(), nullable=True)
        for name, column, referent in _ARTIFACT_FKS:
            op.drop_constraint(name, "chat_artifact", type_="foreignkey")
            op.create_foreign_key(
                name,
                "chat_artifact",
                referent,
                [column],
                ["id"],
                ondelete="SET NULL",
                postgresql_not_valid=True,
            )

        # ---- Add the Library columns of chat_artifact_version.
        op.add_column(
            "chat_artifact_version",
            sa.Column("restored_from_version", sa.Integer(), nullable=True),
        )
        for name, column, referent in _VERSION_FKS:
            op.add_column(
                "chat_artifact_version", sa.Column(column, _UUID, nullable=True)
            )
            op.create_foreign_key(
                name,
                "chat_artifact_version",
                referent,
                [column],
                ["id"],
                ondelete="SET NULL",
                postgresql_not_valid=True,
            )
        for column, type_ in _CHANGE_COLUMNS:
            op.add_column(
                "chat_artifact_version", sa.Column(column, type_, nullable=True)
            )
        op.execute(
            f"ALTER TABLE chat_artifact_version ADD CONSTRAINT {_CHANGE_CHECK} "
            "CHECK ((change_status IS NULL) = (change_format_name IS NULL) "
            "AND (change_status IS NULL) = (change_units IS NULL) "
            "AND (change_status IS NULL) = (change_units_total IS NULL)) NOT VALID"
        )

        # ---- Add the co-edit tables. A checkout row gets a new generation
        # for each write.
        op.execute(sa.schema.CreateSequence(sa.Sequence(CHECKOUT_GENERATION_SEQUENCE)))
        op.create_table(
            "library_checkout",
            sa.Column("id", _UUID, nullable=False),
            sa.Column("chat_session_id", _UUID, nullable=False),
            sa.Column("file_id", _UUID, nullable=False),
            sa.Column("vm_path", sa.Text(), nullable=False),
            sa.Column("base_version", sa.Integer(), nullable=False),
            sa.Column("base_sha256", sa.String(length=64), nullable=False),
            sa.Column("pending_base_version", sa.Integer(), nullable=True),
            sa.Column("pending_sha256", sa.String(length=64), nullable=True),
            sa.Column(
                "generation",
                sa.BigInteger(),
                nullable=False,
                server_default=sa.text(f"nextval('{CHECKOUT_GENERATION_SEQUENCE}')"),
            ),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.PrimaryKeyConstraint("id"),
            sa.ForeignKeyConstraint(
                ["chat_session_id"], ["chat_session.id"], ondelete="CASCADE"
            ),
            sa.ForeignKeyConstraint(
                ["file_id"], ["chat_artifact.id"], ondelete="CASCADE"
            ),
            sa.UniqueConstraint(
                "chat_session_id", "vm_path", name="uq_library_checkout_chat_vm_path"
            ),
        )
        op.create_index("ix_library_checkout_file_id", "library_checkout", ["file_id"])
        op.execute(
            f"ALTER SEQUENCE {CHECKOUT_GENERATION_SEQUENCE} "
            "OWNED BY library_checkout.generation"
        )

        op.create_table(
            "library_chat_file",
            sa.Column("chat_session_id", _UUID, nullable=False),
            sa.Column("file_id", _UUID, nullable=False),
            sa.Column("seen_version", sa.Integer(), nullable=True),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.PrimaryKeyConstraint("chat_session_id", "file_id"),
            sa.ForeignKeyConstraint(
                ["chat_session_id"], ["chat_session.id"], ondelete="CASCADE"
            ),
            sa.ForeignKeyConstraint(
                ["file_id"], ["chat_artifact.id"], ondelete="CASCADE"
            ),
        )
        op.create_index(
            "ix_library_chat_file_file_id", "library_chat_file", ["file_id"]
        )

    if not table_exists(bind, "library_folder", schema):
        with_bounded_lock_wait(bind, add_library_schema, "Adding the Library")

    # ---- Empty chat_artifact: build the indexes plainly and validate the
    # constraints in the migration transaction. Then stop.
    # with_bounded_lock_wait takes a callable that it can retry in a savepoint.
    def build_indexes_and_validate_in_transaction() -> None:
        for name, statement in _INDEXES:
            valid = bind.execute(
                sa.text(
                    "SELECT i.indisvalid FROM pg_index i "
                    "WHERE i.indexrelid = to_regclass(:qualified_name)"
                ),
                {"qualified_name": f'{quoted_schema}."{name}"'},
            ).scalar_one_or_none()
            if valid:
                continue
            if valid is False:
                bind.exec_driver_sql(f'DROP INDEX {quoted_schema}."{name}"')
            # migration-design: allow blocking-index - runs only when chat_artifact has no rows
            bind.exec_driver_sql(
                statement.replace(" CONCURRENTLY", "").format(
                    name=f'"{name}"', schema=quoted_schema
                )
            )
        for table, constraint in _NOT_VALID_CONSTRAINTS:
            bind.exec_driver_sql(
                f"ALTER TABLE {quoted_schema}.{table} VALIDATE CONSTRAINT {constraint}"
            )

    if table_is_empty(bind, "chat_artifact"):
        with_bounded_lock_wait(
            bind,
            build_indexes_and_validate_in_transaction,
            "Building the Library indexes",
        )
        return

    # ---- Commit to release the migration snapshot, which a concurrent build
    # waits for. Do the rest on an AUTOCOMMIT connection.
    bind.commit()
    with bind.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.exec_driver_sql(f"SET lock_timeout = '{LOCK_TIMEOUT}'")
        try:
            # ---- Build each index CONCURRENTLY. Retry a build that another
            # transaction blocks.
            for name, statement in _INDEXES:
                for attempt in range(1, MAX_ATTEMPTS + 1):
                    try:
                        valid = conn.execute(
                            sa.text(
                                "SELECT i.indisvalid FROM pg_index i "
                                "WHERE i.indexrelid = to_regclass(:qualified_name)"
                            ),
                            {"qualified_name": f'{quoted_schema}."{name}"'},
                        ).scalar_one_or_none()
                        if valid is False:
                            # Left by a failed concurrent build.
                            conn.exec_driver_sql(
                                f'DROP INDEX CONCURRENTLY {quoted_schema}."{name}"'
                            )
                        if not valid:
                            conn.exec_driver_sql(
                                statement.format(name=f'"{name}"', schema=quoted_schema)
                            )
                        break
                    except DBAPIError as e:
                        # Deployed runs use asyncpg; migration tests use psycopg2.
                        cause = e.orig.__cause__ if e.orig is not None else None
                        if not (
                            isinstance(cause, asyncpg.exceptions.LockNotAvailableError)
                            or isinstance(e.orig, psycopg2.errors.LockNotAvailable)
                        ):
                            raise
                        if attempt == MAX_ATTEMPTS:
                            raise RuntimeError(
                                f"{name} on {schema}: another transaction blocked "
                                f"it for {MAX_ATTEMPTS} attempts of {LOCK_TIMEOUT}. "
                                "End that transaction and rerun the migration"
                            ) from e
                        logger.warning(
                            "%s on %s: blocked by another transaction, attempt %d/%d",
                            name,
                            schema,
                            attempt,
                            MAX_ATTEMPTS,
                        )
                        time.sleep(RETRY_DELAY_SEC)

            # ---- Make each chat file that can have a search document PENDING
            # with no pickups, in batches by id. The beat sends it, and its
            # pickup deletes the document of a file outside the Library.
            last_id = None
            while True:
                batch_end = conn.execute(
                    sa.text(
                        "SELECT max(id::text)::uuid FROM (SELECT id FROM chat_artifact "
                        "WHERE (CAST(:last_id AS uuid) IS NULL OR id > :last_id) "
                        "ORDER BY id LIMIT :batch_size) batch"
                    ),
                    {"last_id": last_id, "batch_size": REINDEX_BATCH_SIZE},
                ).scalar_one()
                if batch_end is None:
                    break
                conn.execute(
                    sa.text(
                        "UPDATE chat_artifact SET index_status = 'PENDING', "
                        "index_attempts = 0 "
                        "WHERE (CAST(:last_id AS uuid) IS NULL OR id > :last_id) "
                        "AND id <= :batch_end AND root_id IS NULL "
                        "AND index_status <> 'REMOVED'"
                    ),
                    {"last_id": last_id, "batch_end": batch_end},
                )
                last_id = batch_end

            # ---- Validate the constraints. Retry a validation that another
            # transaction blocks.
            for table, constraint in _NOT_VALID_CONSTRAINTS:
                for attempt in range(1, MAX_ATTEMPTS + 1):
                    try:
                        conn.exec_driver_sql(
                            f"ALTER TABLE {quoted_schema}.{table} "
                            f"VALIDATE CONSTRAINT {constraint}"
                        )
                        break
                    except DBAPIError as e:
                        # Deployed runs use asyncpg; migration tests use psycopg2.
                        cause = e.orig.__cause__ if e.orig is not None else None
                        if not (
                            isinstance(cause, asyncpg.exceptions.LockNotAvailableError)
                            or isinstance(e.orig, psycopg2.errors.LockNotAvailable)
                        ):
                            raise
                        if attempt == MAX_ATTEMPTS:
                            raise RuntimeError(
                                f"{constraint} on {schema}: another transaction "
                                f"blocked it for {MAX_ATTEMPTS} attempts of "
                                f"{LOCK_TIMEOUT}. End that transaction and rerun "
                                "the migration"
                            ) from e
                        logger.warning(
                            "%s on %s: blocked by another transaction, attempt %d/%d",
                            constraint,
                            schema,
                            attempt,
                            MAX_ATTEMPTS,
                        )
                        time.sleep(RETRY_DELAY_SEC)
        finally:
            # A pooled connection keeps a plain SET.
            conn.exec_driver_sql("RESET lock_timeout")


def downgrade() -> None:
    bind = op.get_bind()

    # ---- Drop the indexes and the co-edit tables. The deleted files' chunks
    # stay in the document index. Purge those document ids by hand if needed.
    for name, _ in _INDEXES:
        op.drop_index(name, if_exists=True)
    op.drop_table("library_chat_file")
    op.drop_table("library_checkout")
    op.execute(f"DROP SEQUENCE IF EXISTS {CHECKOUT_GENERATION_SEQUENCE}")

    # ---- Delete the doomed files with their file records and large objects.
    # Keep the (bucket, key) of their stored objects.
    objects = [
        (bucket, key)
        for bucket, key in bind.execute(
            sa.text(
                f"{_DOOMED_FILES} SELECT record.bucket_name, record.object_key "
                "FROM file_record record JOIN doomed_files USING (file_id)"
            )
        )
        if bucket and key
    ]
    # FILE_STORE_BACKEND=postgres keeps the bytes in large objects.
    bind.execute(
        sa.text(
            f"{_DOOMED_FILES} SELECT lo_unlink(content.lobj_oid::oid) "
            "FROM file_content content JOIN doomed_files USING (file_id) "
            "WHERE EXISTS (SELECT 1 FROM pg_largeobject_metadata metadata "
            "WHERE metadata.oid = content.lobj_oid::oid)"
        )
    )
    bind.execute(
        sa.text(
            f"{_DOOMED_FILES} DELETE FROM file_record "
            "WHERE file_id IN (SELECT file_id FROM doomed_files)"
        )
    )
    bind.execute(
        sa.text(
            "DELETE FROM chat_artifact "
            "WHERE path IS NULL OR chat_session_id IS NULL OR user_id IS NULL"
        )
    )
    op.execute("UPDATE chat_artifact SET folder_id = NULL WHERE folder_id IS NOT NULL")

    # ---- Commit before the objects go, so a rollback cannot leave records
    # without their objects. A retry finds nothing left to delete.
    bind.commit()

    # ---- Delete the stored objects. Best effort: a failure is logged, and the
    # object stays in the store.
    if objects:
        store = get_default_file_store()
        if isinstance(store, PresignableFileStore):
            for bucket, key in objects:
                try:
                    store.delete_stored_object(bucket, key)
                except Exception:
                    logger.exception(
                        "Could not delete stored object %s/%s; it stays in the store",
                        bucket,
                        key,
                    )

    # ---- Remove the Library columns of chat_artifact_version.
    op.drop_constraint(_CHANGE_CHECK, "chat_artifact_version", type_="check")
    for column, _ in _CHANGE_COLUMNS:
        op.drop_column("chat_artifact_version", column)
    for name, column, _ in _VERSION_FKS:
        op.drop_constraint(name, "chat_artifact_version", type_="foreignkey")
        op.drop_column("chat_artifact_version", column)
    op.drop_column("chat_artifact_version", "restored_from_version")

    # ---- Put back the CASCADE foreign keys and the NOT NULL columns of
    # chat_artifact, then remove its Library columns.
    for name, column, referent in _ARTIFACT_FKS:
        op.drop_constraint(name, "chat_artifact", type_="foreignkey")
        op.create_foreign_key(
            name, "chat_artifact", referent, [column], ["id"], ondelete="CASCADE"
        )
    op.alter_column("chat_artifact", "path", existing_type=sa.Text(), nullable=False)
    op.alter_column("chat_artifact", "user_id", existing_type=_UUID, nullable=False)
    op.alter_column(
        "chat_artifact", "chat_session_id", existing_type=_UUID, nullable=False
    )
    op.drop_constraint(
        "chat_artifact_folder_id_fkey", "chat_artifact", type_="foreignkey"
    )
    op.drop_column("chat_artifact", "searchable")
    op.drop_column("chat_artifact", "ancestor_ids")
    op.drop_column("chat_artifact", "root_id")
    op.drop_column("chat_artifact", "folder_id")

    # ---- Drop the folder and view tables.
    op.drop_table("library_view")
    op.drop_table("library_folder")
