"""Migration 1bb6db1c0cfa over an empty database and over the chat files of a
database from before the Library: the files stay chat files, and a downgrade
that fails changes nothing, so a rerun completes it."""

import os
import subprocess
import sys
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, create_engine, text

from onyx.db.engine.sql_engine import SYNC_DB_API, build_connection_string
from tests.external_dependency_unit.db.shard_test_utils import temporary_database

_BACKEND = Path(__file__).resolve().parents[3]
_BEFORE_LIBRARY = "6df789784adb"
_LIBRARY = "1bb6db1c0cfa"


def _alembic(
    database: str, *args: str, check: bool = True
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=_BACKEND,
        env={**os.environ, "POSTGRES_DB": database},
        check=check,
        capture_output=True,
        text=True,
    )


@pytest.fixture
def old_database() -> Generator[tuple[str, Engine], None, None]:
    """A database at the revision before the Library."""
    with contextmanager(temporary_database)("library_migration") as database:
        _alembic(database, "upgrade", _BEFORE_LIBRARY)
        engine = create_engine(build_connection_string(db=database, db_api=SYNC_DB_API))
        try:
            yield database, engine
        finally:
            engine.dispose()


def _seed_chat_file(engine: Engine, index_status: str) -> UUID:
    """A user, a chat and a published chat file with one version, as the
    schema before the Library holds them."""
    user_id, chat_id, artifact_id = uuid4(), uuid4(), uuid4()
    file_id = f"chat-file-{uuid4()}"
    with engine.begin() as connection:
        connection.execute(
            text(
                'INSERT INTO "user" (id, email, hashed_password, is_active, '
                "is_superuser, is_verified, role) VALUES (:id, :email, 'x', true, "
                "false, true, 'BASIC')"
            ),
            {"id": user_id, "email": f"{user_id}@example.com"},
        )
        connection.execute(
            text(
                "INSERT INTO chat_session (id, user_id, description, deleted, "
                "onyxbot_flow, shared_status) VALUES (:id, :user_id, 'chat', "
                "false, false, 'PRIVATE')"
            ),
            {"id": chat_id, "user_id": user_id},
        )
        connection.execute(
            text(
                "INSERT INTO file_record (file_id, display_name, file_origin, "
                "file_type, file_size) VALUES (:file_id, 'count_to_10.py', "
                "'CHAT_ARTIFACT', 'text/x-python', 10)"
            ),
            {"file_id": file_id},
        )
        connection.execute(
            text(
                "INSERT INTO chat_artifact (id, chat_session_id, user_id, path, "
                "index_status, index_attempts) VALUES (:id, :chat_id, :user_id, "
                "'/workspace/count_to_10.py', :status, 2)"
            ),
            {
                "id": artifact_id,
                "chat_id": chat_id,
                "user_id": user_id,
                "status": index_status,
            },
        )
        connection.execute(
            text(
                "INSERT INTO chat_artifact_version (artifact_id, version, file_id) "
                "VALUES (:id, 1, :file_id)"
            ),
            {"id": artifact_id, "file_id": file_id},
        )
    return artifact_id


def _assert_library_is_complete(engine: Engine) -> None:
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM library_folder")) == 0
        indexes = connection.execute(
            text(
                "SELECT c.relname, i.indisvalid FROM pg_index i "
                "JOIN pg_class c ON c.oid = i.indexrelid "
                "WHERE i.indrelid IN ('chat_artifact'::regclass, "
                "'chat_artifact_version'::regclass)"
            )
        ).all()
        not_validated = connection.scalars(
            text(
                "SELECT conname FROM pg_constraint WHERE NOT convalidated "
                "AND conrelid IN ('chat_artifact'::regclass, "
                "'chat_artifact_version'::regclass)"
            )
        ).all()
    assert {
        "uq_chat_artifact_folder_name",
        "ix_chat_artifact_chat_file_indexed",
        "ix_chat_artifact_version_change_chat_session_id",
    } <= {row.relname for row in indexes}
    assert all(row.indisvalid for row in indexes)
    assert not_validated == []


def _relation_exists(engine: Engine, name: str) -> bool:
    with engine.connect() as connection:
        return bool(
            connection.scalar(
                text("SELECT to_regclass(:name) IS NOT NULL"), {"name": name}
            )
        )


def test_the_upgrade_and_downgrade_of_an_empty_database(
    old_database: tuple[str, Engine],
) -> None:
    database, engine = old_database

    _alembic(database, "upgrade", _LIBRARY)
    _assert_library_is_complete(engine)

    _alembic(database, "downgrade", _BEFORE_LIBRARY)
    assert not _relation_exists(engine, "library_folder")


def test_the_upgrade_keeps_old_chat_files_out_of_the_library(
    old_database: tuple[str, Engine],
) -> None:
    database, engine = old_database
    _seed_chat_file(engine, "INDEXED")
    _seed_chat_file(engine, "FAILED")
    _seed_chat_file(engine, "REMOVED")

    _alembic(database, "upgrade", _LIBRARY)

    with engine.connect() as connection:
        rows = {
            row.id: row
            for row in connection.execute(
                text(
                    "SELECT id, folder_id, root_id, name, index_status, "
                    "index_attempts FROM chat_artifact"
                )
            )
        }
        roots = connection.scalar(text("SELECT count(*) FROM library_folder"))
    assert roots == 0
    _assert_library_is_complete(engine)
    for row in rows.values():
        assert (row.folder_id, row.root_id, row.name) == (None, None, None)
    # The migration changes no index state: the beat removes the documents.
    assert {(row.index_status, row.index_attempts) for row in rows.values()} == {
        ("INDEXED", 2),
        ("FAILED", 2),
        ("REMOVED", 2),
    }


def test_a_failed_downgrade_changes_nothing_and_a_rerun_completes_it(
    old_database: tuple[str, Engine],
) -> None:
    database, engine = old_database
    chat_file_id = _seed_chat_file(engine, "INDEXED")
    upload_id = _seed_chat_file(engine, "INDEXED")
    _alembic(database, "upgrade", _LIBRARY)
    with engine.begin() as connection:
        # A Library upload has no chat, owner or path.
        connection.execute(
            text(
                "UPDATE chat_artifact SET chat_session_id = NULL, user_id = NULL, "
                "path = NULL WHERE id = :id"
            ),
            {"id": upload_id},
        )
        # Blocks the last step, the drop of library_folder.
        connection.execute(text("CREATE VIEW blocker AS SELECT id FROM library_folder"))

    failed = _alembic(database, "downgrade", _BEFORE_LIBRARY, check=False)

    assert failed.returncode != 0
    assert "blocker" in failed.stderr
    assert _relation_exists(engine, "library_chat_file")
    assert _relation_exists(engine, "uq_chat_artifact_folder_name")
    with engine.begin() as connection:
        assert connection.scalar(text("SELECT count(*) FROM chat_artifact")) == 2
        connection.execute(text("DROP VIEW blocker"))

    _alembic(database, "downgrade", _BEFORE_LIBRARY)
    # A crash after the commit leaves the old schema at the Library revision.
    _alembic(database, "stamp", _LIBRARY)
    _alembic(database, "downgrade", _BEFORE_LIBRARY)

    assert not _relation_exists(engine, "library_folder")
    with engine.connect() as connection:
        assert connection.scalars(text("SELECT id FROM chat_artifact")).all() == [
            chat_file_id
        ]
        assert connection.scalar(text("SELECT count(*) FROM file_record")) == 1

    _alembic(database, "upgrade", _LIBRARY)
    _assert_library_is_complete(engine)
