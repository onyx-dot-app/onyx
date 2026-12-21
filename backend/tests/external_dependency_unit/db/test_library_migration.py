"""Migration 1bb6db1c0cfa over the chat files of a database from before the
Library: the files stay chat files, and their search documents go."""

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
_BEFORE_LIBRARY = "24e784f85a01"
_LIBRARY = "1bb6db1c0cfa"


def _upgrade(database: str, revision: str) -> None:
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", revision],
        cwd=_BACKEND,
        env={**os.environ, "POSTGRES_DB": database},
        check=True,
        capture_output=True,
    )


@pytest.fixture
def old_database() -> Generator[tuple[str, Engine], None, None]:
    """A database at the revision before the Library."""
    with contextmanager(temporary_database)("library_migration") as database:
        _upgrade(database, _BEFORE_LIBRARY)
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


def test_the_upgrade_keeps_old_chat_files_out_of_the_library(
    old_database: tuple[str, Engine],
) -> None:
    database, engine = old_database
    indexed = _seed_chat_file(engine, "INDEXED")
    failed = _seed_chat_file(engine, "FAILED")
    removed = _seed_chat_file(engine, "REMOVED")

    _upgrade(database, _LIBRARY)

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
    for row in rows.values():
        assert (row.folder_id, row.root_id, row.name) == (None, None, None)
    # The indexing beat sends the files with a document, and its pickup
    # removes the document of a file outside the Library.
    assert (rows[indexed].index_status, rows[indexed].index_attempts) == (
        "PENDING",
        0,
    )
    assert (rows[failed].index_status, rows[failed].index_attempts) == ("PENDING", 0)
    assert (rows[removed].index_status, rows[removed].index_attempts) == (
        "REMOVED",
        2,
    )
