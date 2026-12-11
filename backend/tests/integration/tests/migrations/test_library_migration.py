"""Migration ac494296dcae moves every chat artifact into its owner's My
Library. It places each artifact whose name is unique in the drive, ignoring
case, and leaves the clashes for adopt_unplaced_files, which then places
them with a free " (n)" name. Its downgrade restores the old constraints."""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Connection, Engine, create_engine, text

from onyx.configs.app_configs import (
    POSTGRES_DB,
    POSTGRES_HOST,
    POSTGRES_PASSWORD,
    POSTGRES_PORT,
    POSTGRES_USER,
)
from onyx.db.engine.sql_engine import (
    SYNC_DB_API,
    build_connection_string,
    get_session_with_current_tenant,
)
from onyx.db.library import adopt_unplaced_files, library_root_id
from tests.integration.common_utils.reset import downgrade_postgres, upgrade_postgres

PREVIOUS_REVISION = "b7d4e9a1c2f3"
REVISION = "ac494296dcae"
_START = datetime(2026, 1, 1, tzinfo=timezone.utc)


@pytest.fixture
def engine() -> Generator[Engine, None, None]:
    upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")
    downgrade_postgres(
        database=POSTGRES_DB, config_name="alembic", revision=PREVIOUS_REVISION
    )
    engine = create_engine(
        build_connection_string(
            db=POSTGRES_DB,
            user=POSTGRES_USER,
            password=POSTGRES_PASSWORD,
            host=POSTGRES_HOST,
            port=POSTGRES_PORT,
            db_api=SYNC_DB_API,
        )
    )
    try:
        yield engine
    finally:
        upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")
        engine.dispose()


class _Seed:
    def __init__(self) -> None:
        self.user_ids: list[UUID] = []
        self.chat_ids: list[UUID] = []
        self.file_ids: list[str] = []
        self.order = 0

    def user(self, conn: Connection) -> UUID:
        user_id = uuid4()
        conn.execute(
            text(
                'INSERT INTO "user" (id, email, hashed_password, is_active, '
                "is_superuser, is_verified) VALUES (:id, :email, '', true, false, true)"
            ),
            {"id": user_id, "email": f"library-{user_id.hex[:8]}@example.com"},
        )
        self.user_ids.append(user_id)
        return user_id

    def chat(self, conn: Connection, user_id: UUID, *, deleted: bool = False) -> UUID:
        chat_id = uuid4()
        conn.execute(
            text(
                "INSERT INTO chat_session (id, user_id, deleted, shared_status, "
                "onyxbot_flow) VALUES (:id, :user_id, :deleted, 'PRIVATE', false)"
            ),
            {"id": chat_id, "user_id": user_id, "deleted": deleted},
        )
        self.chat_ids.append(chat_id)
        return chat_id

    def file(self, conn: Connection, name: str, size: int = 1) -> str:
        file_id = str(uuid4())
        conn.execute(
            text(
                "INSERT INTO file_record (file_id, display_name, file_origin, "
                "file_type, bucket_name, object_key, file_size) "
                "VALUES (:id, :name, 'CHAT_ARTIFACT', 'text/plain', 'b', :id, :size)"
            ),
            {"id": file_id, "name": name, "size": size},
        )
        self.file_ids.append(file_id)
        return file_id

    def artifact(
        self,
        conn: Connection,
        user_id: UUID,
        chat_id: UUID,
        file_names: list[str],
        *,
        name: str | None = None,
        index_status: str = "INDEXED",
    ) -> UUID:
        """An artifact with one version for each file name, oldest first;
        its created_at follows the seed order."""
        artifact_id = uuid4()
        self.order += 1
        conn.execute(
            text(
                "INSERT INTO chat_artifact (id, chat_session_id, user_id, path, "
                "name, created_at, index_status) VALUES (:id, :chat_id, :user_id, "
                ":path, :name, :created_at, :status)"
            ),
            {
                "id": artifact_id,
                "chat_id": chat_id,
                "user_id": user_id,
                "path": f"/w/{artifact_id}",
                "name": name,
                "created_at": _START + timedelta(minutes=self.order),
                "status": index_status,
            },
        )
        for version, file_name in enumerate(file_names, start=1):
            conn.execute(
                text(
                    "INSERT INTO chat_artifact_version (artifact_id, version, "
                    "file_id) VALUES (:artifact_id, :version, :file_id)"
                ),
                {
                    "artifact_id": artifact_id,
                    "version": version,
                    "file_id": self.file(conn, file_name),
                },
            )
        return artifact_id

    def cleanup(self, engine: Engine) -> None:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "DELETE FROM chat_artifact WHERE user_id = ANY(:users) "
                    "OR chat_session_id = ANY(:chats)"
                ),
                {"users": self.user_ids, "chats": self.chat_ids},
            )
            if conn.execute(text("SELECT to_regclass('library_folder')")).scalar():
                conn.execute(
                    text(
                        "DELETE FROM library_folder WHERE owner_user_id = ANY(:users)"
                    ),
                    {"users": self.user_ids},
                )
            conn.execute(
                text("DELETE FROM chat_session WHERE id = ANY(:ids)"),
                {"ids": self.chat_ids},
            )
            conn.execute(
                text('DELETE FROM "user" WHERE id = ANY(:ids)'), {"ids": self.user_ids}
            )
            conn.execute(
                text("DELETE FROM file_record WHERE file_id = ANY(:ids)"),
                {"ids": self.file_ids},
            )


def _placement(conn: Connection, artifact_id: UUID) -> tuple[UUID | None, str | None]:
    row = conn.execute(
        text("SELECT folder_id, name FROM chat_artifact WHERE id = :id"),
        {"id": artifact_id},
    ).one()
    return row.folder_id, row.name


def _assert_placed_to_index(
    conn: Connection, artifact_id: UUID, root_id: UUID, name: str
) -> None:
    row = conn.execute(
        text(
            "SELECT folder_id, root_id, name, index_status FROM chat_artifact "
            "WHERE id = :id"
        ),
        {"id": artifact_id},
    ).one()
    assert tuple(row) == (root_id, root_id, name, "PENDING")


def test_the_upgrade_places_unique_names_and_adopt_places_the_clashes(
    engine: Engine,
) -> None:
    seed = _Seed()
    try:
        with engine.begin() as conn:
            first_user, second_user = seed.user(conn), seed.user(conn)
            chat = seed.chat(conn, first_user)
            other_chat = seed.chat(conn, first_user)
            lower = seed.artifact(conn, first_user, chat, ["a.txt"])
            upper = seed.artifact(conn, first_user, chat, ["A.txt"])
            numbered = seed.artifact(conn, first_user, chat, ["a (2).txt"])
            renamed = seed.artifact(
                conn, first_user, chat, ["draft.md"], name="Plan.md"
            )
            # Its newest version's object is missing, so the name is the
            # older version's.
            missing_newest = seed.artifact(
                conn, first_user, chat, ["older.md", "newer.md"]
            )
            conn.execute(
                text(
                    "UPDATE file_record SET file_size = -1 WHERE file_id = "
                    "(SELECT file_id FROM chat_artifact_version "
                    "WHERE artifact_id = :id AND version = 2)"
                ),
                {"id": missing_newest},
            )
            versionless = seed.artifact(conn, first_user, chat, [])
            removed = seed.artifact(
                conn, first_user, other_chat, ["notes.md"], index_status="REMOVED"
            )
            # Another drive: the same name does not clash.
            theirs = seed.artifact(
                conn, second_user, seed.chat(conn, second_user), ["a.txt"]
            )
            # Old code hid the files of a soft-deleted chat; it is a normal
            # file now.
            deleted_chat = seed.chat(conn, first_user, deleted=True)
            hidden = seed.artifact(
                conn, first_user, deleted_chat, ["hidden.md"], index_status="REMOVED"
            )
            # Its name clashes with "a.txt", so it waits for adopt as any
            # clash does.
            hidden_clash = seed.artifact(
                conn, first_user, deleted_chat, ["A.TXT"], index_status="REMOVED"
            )

        upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision=REVISION)

        first_root = library_root_id(first_user)
        second_root = library_root_id(second_user)
        with engine.connect() as conn:
            roots = {
                row.owner_user_id: (row.id, row.root_id, row.parent_id, row.name)
                for row in conn.execute(
                    text(
                        "SELECT id, root_id, parent_id, owner_user_id, name "
                        "FROM library_folder WHERE owner_user_id = ANY(:users)"
                    ),
                    {"users": seed.user_ids},
                )
            }
            assert roots == {
                first_user: (first_root, first_root, None, "My Library"),
                second_user: (second_root, second_root, None, "My Library"),
            }
            assert _placement(conn, lower) == (first_root, "a.txt")
            # "A.txt" clashes with "a.txt" and stays for adopt.
            assert _placement(conn, upper) == (None, None)
            assert _placement(conn, numbered) == (first_root, "a (2).txt")
            assert _placement(conn, renamed) == (first_root, "Plan.md")
            assert _placement(conn, missing_newest) == (first_root, "older.md")
            assert _placement(conn, theirs) == (second_root, "a.txt")
            assert (
                conn.execute(
                    text("SELECT count(*) FROM chat_artifact WHERE id = :id"),
                    {"id": versionless},
                ).scalar_one()
                == 0
            )
            # REMOVED for another reason: a live Library file, to index again.
            assert (
                conn.execute(
                    text("SELECT index_status FROM chat_artifact WHERE id = :id"),
                    {"id": removed},
                ).scalar_one()
                == "PENDING"
            )
            _assert_placed_to_index(conn, hidden, first_root, "hidden.md")
            assert _placement(conn, hidden_clash) == (None, None)
            provenance = conn.execute(
                text(
                    "SELECT chat_session_id, created_by_user_id, content_sha256 "
                    "FROM chat_artifact_version WHERE artifact_id = :id"
                ),
                {"id": removed},
            ).one()
            assert tuple(provenance) == (other_chat, first_user, None)
            set_null = {
                row.conname: row.confdeltype
                for row in (
                    conn.execute(
                        text(
                            "SELECT conname, confdeltype::text FROM pg_constraint WHERE "
                            "conname IN ('chat_artifact_chat_session_id_fkey', "
                            "'chat_artifact_user_id_fkey')"
                        )
                    ).tuples()
                )
            }
            assert set_null == {
                "chat_artifact_chat_session_id_fkey": "n",
                "chat_artifact_user_id_fkey": "n",
            }

        # Old code, still running in the deploy, publishes into the deleted
        # chat: adopt places the unplaced row as a normal file too.
        with engine.begin() as conn:
            late = seed.artifact(conn, first_user, deleted_chat, ["late.md"])
        with get_session_with_current_tenant() as db_session:
            adopt_unplaced_files(db_session)
        with engine.connect() as conn:
            # The lowest free suffix: "a (2).txt" is taken.
            assert _placement(conn, upper) == (first_root, "A (3).txt")
            _assert_placed_to_index(conn, hidden_clash, first_root, "A (4).TXT")
            _assert_placed_to_index(conn, late, first_root, "late.md")
    finally:
        seed.cleanup(engine)


def test_the_downgrade_restores_the_old_constraints(engine: Engine) -> None:
    seed = _Seed()
    try:
        with engine.begin() as conn:
            user_id = seed.user(conn)
            kept_chat = seed.chat(conn, user_id)
            deleted_chat = seed.chat(conn, user_id)
            pathless = seed.artifact(conn, user_id, kept_chat, ["pathless.md"])
            orphaned = seed.artifact(conn, user_id, deleted_chat, ["orphan.md"])
        upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision=REVISION)
        with engine.begin() as conn:
            conn.execute(
                text("UPDATE chat_artifact SET path = NULL WHERE id = :id"),
                {"id": pathless},
            )
            orphan_files = list(
                conn.execute(
                    text(
                        "SELECT file_id FROM chat_artifact_version "
                        "WHERE artifact_id = :id"
                    ),
                    {"id": orphaned},
                ).scalars()
            )
            conn.execute(
                text("DELETE FROM chat_session WHERE id = :id"), {"id": deleted_chat}
            )

        downgrade_postgres(
            database=POSTGRES_DB, config_name="alembic", revision=PREVIOUS_REVISION
        )

        with engine.connect() as conn:
            assert (
                conn.execute(
                    text("SELECT path FROM chat_artifact WHERE id = :id"),
                    {"id": pathless},
                ).scalar_one()
                == f"/library/{pathless}"
            )
            assert (
                conn.execute(
                    text("SELECT count(*) FROM chat_artifact WHERE id = :id"),
                    {"id": orphaned},
                ).scalar_one()
                == 0
            )
            assert (
                conn.execute(
                    text("SELECT count(*) FROM file_record WHERE file_id = ANY(:ids)"),
                    {"ids": orphan_files},
                ).scalar_one()
                == 0
            )
            nullable = {
                row.column_name: row.is_nullable
                for row in (
                    conn.execute(
                        text(
                            "SELECT column_name, is_nullable FROM information_schema.columns "
                            "WHERE table_schema = current_schema() "
                            "AND table_name = 'chat_artifact' AND column_name IN "
                            "('chat_session_id', 'user_id', 'path', 'name')"
                        )
                    ).tuples()
                )
            }
            assert nullable == {
                "chat_session_id": "NO",
                "user_id": "NO",
                "path": "NO",
                "name": "YES",
            }
            cascades = set(
                conn.execute(
                    text(
                        "SELECT confdeltype::text FROM pg_constraint WHERE "
                        "conname IN ('chat_artifact_chat_session_id_fkey', "
                        "'chat_artifact_user_id_fkey')"
                    )
                ).scalars()
            )
            assert cascades == {"c"}
            assert (
                conn.execute(text("SELECT to_regclass('library_folder')")).scalar_one()
                is None
            )
    finally:
        seed.cleanup(engine)
