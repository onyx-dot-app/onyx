"""add the Library

Library folders, views, checkouts, chat files and file changes, and the Library columns of
chat_artifact and chat_artifact_version. A file outlives its chat: its chat,
owner and path become nullable, and their foreign keys ON DELETE SET NULL.

The schema changes run in the migration transaction, in with_bounded_lock_wait.
Then the migration commits and, on an AUTOCOMMIT connection, puts the
existing chat files into their owner's My files root (the chat artifact
indexing beat places the rest, and the files of old pods), builds the chat_artifact
and chat_artifact_version indexes CONCURRENTLY and validates the foreign keys.
(1) The two tables hold one row per chat file and per saved version: millions
on the largest deployment. (2) Chat file publishes, uploads, renames and
restores write them, and a user notices a blocked chat. (3) The migration runs
once per tenant schema, and a concurrent build waits for the older
transactions of every schema. A retry after the commit skips the schema
changes and repeats only the idempotent second part.

When chat_artifact is empty, as in a new tenant schema, there is nothing to
place: the indexes are built plainly and the foreign keys validated in the
migration transaction. (1) The plain build runs only when chat_artifact has no
rows, so chat_artifact_version (its child) has none either. (2) With no rows,
the build holds its locks for milliseconds. (3) It does not wait for the
transactions of other schemas, as a concurrent build does.

Revision ID: 1bb6db1c0cfa
Revises: 24e784f85a01
Create Date: 2026-12-18 12:00:00.000000

"""

import logging
import time
from collections.abc import Callable

import asyncpg.exceptions
import psycopg2.errors
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from onyx.db.engine.migration_catalog import table_exists, table_is_empty
from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait
from onyx.db.library_backfill import backfill_library_rows
from onyx.file_store.file_store import PresignableFileStore, get_default_file_store

# revision identifiers, used by Alembic.
revision = "1bb6db1c0cfa"
down_revision = "24e784f85a01"
branch_labels = None
depends_on = None

logger = logging.getLogger("alembic.runtime.migration")

_UUID = postgresql.UUID(as_uuid=True)

# Frozen copy of onyx.file_store.constants.ARTIFACT_TEXT_FILE_PREFIX.
ARTIFACT_TEXT_FILE_PREFIX = "artifact_text_"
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
)
_NOT_VALID_FKS = (
    ("chat_artifact", "chat_artifact_folder_id_fkey"),
    *(("chat_artifact", name) for name, _, _ in _ARTIFACT_FKS),
    *(("chat_artifact_version", name) for name, _, _ in _VERSION_FKS),
)

LOCK_TIMEOUT = "60s"
MAX_ATTEMPTS = 10
RETRY_DELAY_SEC = 5
BACKFILL_BATCH_SIZE = 500

# Serves the queue query of the backfill and of its periodic repair.
_NEVER_PLACED_INDEX = (
    "ix_chat_artifact_never_placed",
    "CREATE INDEX CONCURRENTLY {name} ON {schema}.chat_artifact "
    "(created_at, id) WHERE folder_id IS NULL AND root_id IS NULL "
    "AND user_id IS NOT NULL",
)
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
    # The lists of a user's files, newest change first.
    (
        "ix_chat_artifact_root_id_updated_at",
        "CREATE INDEX CONCURRENTLY {name} ON {schema}.chat_artifact "
        "(root_id, updated_at DESC)",
    ),
)


def upgrade() -> None:
    bind = op.get_bind()
    schema: str = bind.execute(sa.text("SELECT current_schema()")).scalar_one()
    if not table_exists(bind, "library_folder", schema):
        with_bounded_lock_wait(bind, _add_library_schema, "Adding the Library")
    if table_is_empty(bind, "chat_artifact"):
        with_bounded_lock_wait(
            bind,
            lambda: _build_indexes_and_validate_in_transaction(bind, schema),
            "Building the Library indexes",
        )
        return
    # Release the migration snapshot, which a concurrent build waits for.
    bind.commit()
    with bind.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.exec_driver_sql(f"SET lock_timeout = '{LOCK_TIMEOUT}'")
        try:
            _build_index(conn, schema, *_NEVER_PLACED_INDEX)
            _backfill(bind)
            for name, statement in _INDEXES:
                _build_index(conn, schema, name, statement)
            _validate_fks(conn, schema)
        finally:
            # A pooled connection keeps a plain SET.
            conn.exec_driver_sql("RESET lock_timeout")


def _build_indexes_and_validate_in_transaction(
    bind: sa.engine.Connection, schema: str
) -> None:
    quoted_schema = bind.dialect.identifier_preparer.quote_identifier(schema)
    for name, statement in (_NEVER_PLACED_INDEX, *_INDEXES):
        valid = _index_is_valid(bind, schema, name)
        if valid:
            continue
        if valid is False:
            bind.exec_driver_sql(f"DROP INDEX {_qualified(bind, schema, name)}")
        # migration-design: allow blocking-index - runs only when chat_artifact has no rows
        bind.exec_driver_sql(
            statement.replace(" CONCURRENTLY", "").format(
                name=f'"{name}"', schema=quoted_schema
            )
        )
    for table, constraint in _NOT_VALID_FKS:
        bind.exec_driver_sql(
            f"ALTER TABLE {quoted_schema}.{table} VALIDATE CONSTRAINT {constraint}"
        )


def _add_library_schema() -> None:
    _add_folder_tables()
    _add_file_columns()
    _add_version_columns()
    _add_coedit_tables()


def _timestamp(name: str) -> sa.Column:
    return sa.Column(
        name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )


def _uuid_array(name: str) -> sa.Column:
    return sa.Column(name, postgresql.ARRAY(_UUID), nullable=False, server_default="{}")


def _searchable() -> sa.Column:
    return sa.Column(
        "searchable", sa.Boolean(), nullable=False, server_default=sa.text("true")
    )


def _add_folder_tables() -> None:
    op.create_table(
        "library_folder",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("root_id", _UUID, nullable=False),
        sa.Column("parent_id", _UUID, nullable=True),
        _uuid_array("ancestor_ids"),
        sa.Column("owner_user_id", _UUID, nullable=True),
        sa.Column("project_id", sa.Integer(), nullable=True),
        sa.Column("name", sa.Text(), nullable=False),
        _searchable(),
        sa.Column("created_by_user_id", _UUID, nullable=True),
        _timestamp("created_at"),
        _timestamp("updated_at"),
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
            "(parent_id IS NULL) = (root_id = id)", name="ck_library_folder_root_id"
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
        _timestamp("last_opened_at"),
        sa.PrimaryKeyConstraint("user_id", "file_id"),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["file_id"], ["chat_artifact.id"], ondelete="CASCADE"),
    )
    op.create_index("ix_library_view_file_id", "library_view", ["file_id"])


def _add_file_columns() -> None:
    for column in (
        sa.Column("folder_id", _UUID, nullable=True),
        sa.Column("root_id", _UUID, nullable=True),
        _uuid_array("ancestor_ids"),
        _searchable(),
    ):
        op.add_column("chat_artifact", column)
    op.create_foreign_key(
        "chat_artifact_folder_id_fkey",
        "chat_artifact",
        "library_folder",
        ["folder_id"],
        ["id"],
        ondelete="SET NULL",
        postgresql_not_valid=True,
    )
    for column, column_type in (
        ("chat_session_id", _UUID),
        ("user_id", _UUID),
        ("path", sa.Text()),
    ):
        op.alter_column(
            "chat_artifact", column, existing_type=column_type, nullable=True
        )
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


def _add_version_columns() -> None:
    op.add_column(
        "chat_artifact_version",
        sa.Column("restored_from_version", sa.Integer(), nullable=True),
    )
    for name, column, referent in _VERSION_FKS:
        op.add_column("chat_artifact_version", sa.Column(column, _UUID, nullable=True))
        op.create_foreign_key(
            name,
            "chat_artifact_version",
            referent,
            [column],
            ["id"],
            ondelete="SET NULL",
            postgresql_not_valid=True,
        )


def _add_coedit_tables() -> None:
    # A new generation for each write of a checkout row.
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
        _timestamp("created_at"),
        _timestamp("updated_at"),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(
            ["chat_session_id"], ["chat_session.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["file_id"], ["chat_artifact.id"], ondelete="CASCADE"),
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
        "library_file_change",
        sa.Column("file_id", _UUID, nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("base_version", sa.Integer(), nullable=True),
        sa.Column("merged_over_version", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("format_name", sa.String(), nullable=False),
        sa.Column("chat_session_id", _UUID, nullable=True),
        sa.Column("purpose", sa.Text(), nullable=True),
        sa.Column(
            "changes",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "changes_total", sa.Integer(), nullable=False, server_default=sa.text("0")
        ),
        _timestamp("created_at"),
        sa.PrimaryKeyConstraint("file_id", "version"),
        sa.ForeignKeyConstraint(
            ["file_id", "version"],
            ["chat_artifact_version.artifact_id", "chat_artifact_version.version"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["chat_session_id"], ["chat_session.id"], ondelete="SET NULL"
        ),
    )
    op.create_index(
        "ix_library_file_change_chat_session_id",
        "library_file_change",
        ["chat_session_id"],
    )

    op.create_table(
        "library_chat_file",
        sa.Column("chat_session_id", _UUID, nullable=False),
        sa.Column("file_id", _UUID, nullable=False),
        sa.Column("seen_version", sa.Integer(), nullable=True),
        _timestamp("updated_at"),
        sa.PrimaryKeyConstraint("chat_session_id", "file_id"),
        sa.ForeignKeyConstraint(
            ["chat_session_id"], ["chat_session.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["file_id"], ["chat_artifact.id"], ondelete="CASCADE"),
    )
    op.create_index("ix_library_chat_file_file_id", "library_chat_file", ["file_id"])


def _backfill(bind: sa.engine.Connection) -> None:
    # Each batch commits on its own. A batch that other transactions hold
    # stops the loop; the chat artifact indexing beat places those files.
    while True:
        with Session(bind=bind) as db_session:
            moved = backfill_library_rows(db_session, BACKFILL_BATCH_SIZE)
            db_session.commit()
        if moved == 0:
            return


def _qualified(conn: sa.engine.Connection, schema: str, name: str) -> str:
    return f'{conn.dialect.identifier_preparer.quote_identifier(schema)}."{name}"'


def _index_is_valid(conn: sa.engine.Connection, schema: str, name: str) -> bool | None:
    """None when the index does not exist."""
    return conn.execute(
        sa.text(
            "SELECT i.indisvalid FROM pg_index i "
            "WHERE i.indexrelid = to_regclass(:qualified_name)"
        ),
        {"qualified_name": _qualified(conn, schema, name)},
    ).scalar_one_or_none()


def _is_lock_timeout(e: DBAPIError) -> bool:
    # Deployed runs use asyncpg; migration tests use psycopg2.
    cause = e.orig.__cause__ if e.orig is not None else None
    return isinstance(cause, asyncpg.exceptions.LockNotAvailableError) or isinstance(
        e.orig, psycopg2.errors.LockNotAvailable
    )


def _with_lock_retry(label: str, schema: str, action: Callable[[], object]) -> None:
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            action()
            return
        except DBAPIError as e:
            if not _is_lock_timeout(e):
                raise
            if attempt == MAX_ATTEMPTS:
                raise RuntimeError(
                    f"{label} on {schema}: another transaction blocked it for "
                    f"{MAX_ATTEMPTS} attempts of {LOCK_TIMEOUT}. End that "
                    "transaction and rerun the migration"
                ) from e
            logger.warning(
                "%s on %s: blocked by another transaction, attempt %d/%d",
                label,
                schema,
                attempt,
                MAX_ATTEMPTS,
            )
            time.sleep(RETRY_DELAY_SEC)


def _build_index(
    conn: sa.engine.Connection, schema: str, name: str, statement: str
) -> None:
    def build() -> None:
        valid = _index_is_valid(conn, schema, name)
        if valid:
            return
        if valid is False:
            # Left by a failed concurrent build.
            conn.exec_driver_sql(
                f"DROP INDEX CONCURRENTLY {_qualified(conn, schema, name)}"
            )
        conn.exec_driver_sql(
            statement.format(
                name=f'"{name}"',
                schema=conn.dialect.identifier_preparer.quote_identifier(schema),
            )
        )

    _with_lock_retry(name, schema, build)


def _validate_fks(conn: sa.engine.Connection, schema: str) -> None:
    quoted_schema = conn.dialect.identifier_preparer.quote_identifier(schema)
    for table, constraint in _NOT_VALID_FKS:
        _with_lock_retry(
            constraint,
            schema,
            lambda table=table, constraint=constraint: conn.exec_driver_sql(
                f"ALTER TABLE {quoted_schema}.{table} VALIDATE CONSTRAINT {constraint}"
            ),
        )


# The files the old schema cannot hold (no chat, no owner or no path), and the
# file records of their versions that no kept version uses.
_DOOMED_FILES = f"""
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
    UNION ALL SELECT is_doomed, '{ARTIFACT_TEXT_FILE_PREFIX}' || file_id FROM versions
), doomed_files AS (
    SELECT file_id FROM files WHERE is_doomed AND file_id IS NOT NULL
    EXCEPT
    SELECT file_id FROM files WHERE NOT is_doomed AND file_id IS NOT NULL
)
"""


def _delete_doomed_files() -> list[tuple[str, str]]:
    """Delete the doomed files with their file records and large objects.
    Return the (bucket, key) of their stored objects."""
    bind = op.get_bind()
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
    return objects


def _delete_stored_objects(objects: list[tuple[str, str]]) -> None:
    """Best effort: a failure is logged, and the object stays in the store."""
    if not objects:
        return
    store = get_default_file_store()
    if not isinstance(store, PresignableFileStore):
        return
    for bucket, key in objects:
        try:
            store.delete_stored_object(bucket, key)
        except Exception:
            logger.exception(
                "Could not delete stored object %s/%s; it stays in the store",
                bucket,
                key,
            )


def downgrade() -> None:
    # The deleted files' chunks stay in the document index. Purge those
    # document ids by hand if needed.
    for name in (_NEVER_PLACED_INDEX[0], *(name for name, _ in _INDEXES)):
        op.drop_index(name, if_exists=True)
    op.drop_table("library_chat_file")
    op.drop_table("library_file_change")
    op.drop_table("library_checkout")
    op.execute(f"DROP SEQUENCE IF EXISTS {CHECKOUT_GENERATION_SEQUENCE}")

    objects = _delete_doomed_files()
    op.execute("UPDATE chat_artifact SET folder_id = NULL WHERE folder_id IS NOT NULL")
    # Commit before the objects go, so a rollback cannot leave records without
    # their objects. A retry finds nothing left to delete.
    op.get_bind().commit()
    _delete_stored_objects(objects)

    for name, column, _ in _VERSION_FKS:
        op.drop_constraint(name, "chat_artifact_version", type_="foreignkey")
        op.drop_column("chat_artifact_version", column)
    op.drop_column("chat_artifact_version", "restored_from_version")

    for name, column, referent in _ARTIFACT_FKS:
        op.drop_constraint(name, "chat_artifact", type_="foreignkey")
        op.create_foreign_key(
            name, "chat_artifact", referent, [column], ["id"], ondelete="CASCADE"
        )
    for column, column_type in (
        ("path", sa.Text()),
        ("user_id", _UUID),
        ("chat_session_id", _UUID),
    ):
        op.alter_column(
            "chat_artifact", column, existing_type=column_type, nullable=False
        )
    op.drop_constraint(
        "chat_artifact_folder_id_fkey", "chat_artifact", type_="foreignkey"
    )
    for column in ("searchable", "ancestor_ids", "root_id", "folder_id"):
        op.drop_column("chat_artifact", column)

    op.drop_table("library_view")
    op.drop_table("library_folder")
