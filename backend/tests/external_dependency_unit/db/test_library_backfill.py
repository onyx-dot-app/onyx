"""move_chat_files_to_library moves the chat files that the publish tool made
before the Library into their owner's My files, on the terms of a save, and a
second run changes nothing."""

from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from onyx.configs.constants import DEFAULT_PERSONA_ID, FileOrigin, MessageType
from onyx.db.chat import create_chat_session__no_commit
from onyx.db.enums import AccountType, ChatArtifactIndexStatus
from onyx.db.library_backfill import move_chat_files_to_library
from onyx.db.library_roots import MY_FILES_ROOT_NAME, my_files_root_id
from onyx.db.models import (
    ChatArtifact,
    ChatArtifactVersion,
    ChatMessage,
    ChatSession,
    FileRecord,
    LibraryFolder,
)
from onyx.file_store.file_store import FILE_SIZE_MISSING_SENTINEL
from tests.external_dependency_unit.conftest import MakeTestUser

pytestmark = pytest.mark.usefixtures("tenant_context")

_START = datetime(2020, 1, 1, tzinfo=UTC)


@pytest.fixture
def rollback(db_session: Session) -> Generator[None, None, None]:
    yield
    # Nothing commits, so the rows go with the rollback.
    db_session.rollback()


def _chat_file(
    db_session: Session,
    user_id: UUID,
    file_name: str,
    minute: int,
    *,
    chat_id: UUID | None = None,
) -> UUID:
    """A chat file as the publish tool made it before the Library: no
    folder, no root, two versions, named only by its file name."""
    if chat_id is None:
        chat_id = create_chat_session__no_commit(
            db_session, "backfill", user_id, DEFAULT_PERSONA_ID
        ).id
    artifact = ChatArtifact(
        id=uuid4(),
        chat_session_id=chat_id,
        user_id=user_id,
        path=f"/outputs/{file_name}",
        created_at=_START + timedelta(minutes=minute),
        index_status=ChatArtifactIndexStatus.REMOVED,
        index_attempts=3,
    )
    db_session.add(artifact)
    db_session.flush()
    for version in (1, 2):
        file_id = f"library-backfill-{uuid4()}"
        db_session.add(
            FileRecord(
                file_id=file_id,
                display_name=file_name,
                file_origin=FileOrigin.CHAT_ARTIFACT,
                bucket_name="test",
                object_key=file_id,
                file_size=1,
            )
        )
        db_session.flush()
        db_session.add(
            ChatArtifactVersion(
                artifact_id=artifact.id,
                version=version,
                file_id=file_id,
                chat_session_id=chat_id,
                created_by_user_id=user_id,
            )
        )
    db_session.flush()
    return artifact.id


_Placement = tuple[UUID | None, UUID | None, list[UUID], str | None, UUID | None]


def _placements(db_session: Session, ids: list[UUID]) -> dict[UUID, _Placement]:
    db_session.expire_all()
    rows = {}
    for artifact_id in ids:
        row = db_session.get_one(ChatArtifact, artifact_id)
        rows[artifact_id] = (
            row.folder_id,
            row.root_id,
            list(row.ancestor_ids),
            row.name,
            row.chat_session_id,
        )
    return rows


def _run_until_done(db_session: Session) -> None:
    # A batch of 2 puts the seeded rows in more than one batch.
    for _ in range(10_000):
        if move_chat_files_to_library(db_session, batch_size=2) == 0:
            return
    raise AssertionError("the move did not finish")


@pytest.mark.usefixtures("rollback")
def test_chat_files_move_to_my_files_and_a_second_run_changes_nothing(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    alice = make_test_user("library_backfill_a").id
    bob = make_test_user("library_backfill_b").id
    first_report = _chat_file(db_session, alice, "Report.pdf", 0)
    notes = _chat_file(db_session, alice, "notes.txt", 1)
    # The same name in another of Alice's chats clashes in her root.
    second_report = _chat_file(db_session, alice, "report.pdf", 2)
    # Bob's root is another folder, so his file keeps its name.
    bob_report = _chat_file(db_session, bob, "report.pdf", 3)
    ids = [first_report, notes, second_report, bob_report]
    chats = {
        artifact_id: db_session.get_one(ChatArtifact, artifact_id).chat_session_id
        for artifact_id in ids
    }

    _run_until_done(db_session)
    first = _placements(db_session, ids)
    assert move_chat_files_to_library(db_session, batch_size=100) == 0
    assert _placements(db_session, ids) == first

    for owner in (alice, bob):
        roots = db_session.scalars(
            select(LibraryFolder).where(LibraryFolder.owner_user_id == owner)
        ).all()
        assert [(r.id, r.parent_id, r.name) for r in roots] == [
            (my_files_root_id(owner), None, MY_FILES_ROOT_NAME)
        ]
    expected = {
        first_report: (alice, "Report.pdf"),
        notes: (alice, "notes.txt"),
        second_report: (alice, "report (2).pdf"),
        bob_report: (bob, "report.pdf"),
    }
    for artifact_id, (owner, name) in expected.items():
        root = my_files_root_id(owner)
        # The file keeps its chat, so the chat still shows it.
        assert first[artifact_id] == (root, root, [root], name, chats[artifact_id])
        row = db_session.get_one(ChatArtifact, artifact_id)
        # Search did not hold the chat file; in My files it does.
        assert (row.index_status, row.index_attempts) == (
            ChatArtifactIndexStatus.PENDING,
            0,
        )


@pytest.mark.usefixtures("rollback")
def test_files_that_a_save_would_not_take_stay_chat_files(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    """A file of a deleted chat, of a subagent chat, of a chat of another
    user, or of an anonymous user or service account stays where it is."""
    owner = make_test_user("library_backfill_owner")
    other = make_test_user("library_backfill_other")
    anonymous = make_test_user("library_backfill_anon", AccountType.ANONYMOUS)
    service = make_test_user("library_backfill_svc", AccountType.SERVICE_ACCOUNT)

    deleted_chat = create_chat_session__no_commit(
        db_session, "deleted", owner.id, DEFAULT_PERSONA_ID
    )
    deleted_chat.deleted = True
    in_deleted_chat = _chat_file(
        db_session, owner.id, "gone.md", 0, chat_id=deleted_chat.id
    )

    root_chat = create_chat_session__no_commit(
        db_session, "root", owner.id, DEFAULT_PERSONA_ID
    )
    kept = _chat_file(db_session, owner.id, "kept.md", 1, chat_id=root_chat.id)
    child_chat = create_chat_session__no_commit(
        db_session, "child", owner.id, DEFAULT_PERSONA_ID
    )
    in_child_chat = _chat_file(
        db_session, owner.id, "child.md", 2, chat_id=child_chat.id
    )
    _mark_spawned(db_session, child_chat.id, root_chat.id)

    others_chat = create_chat_session__no_commit(
        db_session, "others", other.id, DEFAULT_PERSONA_ID
    )
    in_others_chat = _chat_file(
        db_session, owner.id, "theirs.md", 3, chat_id=others_chat.id
    )
    of_anonymous = _chat_file(db_session, anonymous.id, "anon.md", 4)
    of_service = _chat_file(db_session, service.id, "svc.md", 5)
    stays = [in_deleted_chat, in_child_chat, in_others_chat, of_anonymous, of_service]

    _run_until_done(db_session)

    placements = _placements(db_session, [*stays, kept])
    root = my_files_root_id(owner.id)
    assert placements[kept][:2] == (root, root)
    for artifact_id in stays:
        assert placements[artifact_id][:2] == (None, None)


def _mark_spawned(db_session: Session, child_id: UUID, parent_id: UUID) -> None:
    """Make `child_id` a subagent chat of `parent_id`."""
    message = ChatMessage(
        chat_session_id=parent_id,
        message="spawn",
        token_count=1,
        message_type=MessageType.USER,
    )
    db_session.add(message)
    db_session.flush()
    db_session.execute(
        update(ChatSession)
        .where(ChatSession.id == child_id)
        .values(spawned_by_message_id=message.id)
    )
    db_session.flush()


@pytest.mark.usefixtures("rollback")
def test_a_file_with_no_available_version_takes_its_path_name(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    """Every Library file has a name, also one whose versions are all
    unavailable: a folder's name checks read only ChatArtifact.name."""
    owner = make_test_user("library_backfill_missing").id
    artifact_id = _chat_file(db_session, owner, "lost.md", 0)
    for version in db_session.scalars(
        select(ChatArtifactVersion).where(
            ChatArtifactVersion.artifact_id == artifact_id
        )
    ):
        record = db_session.get_one(FileRecord, version.file_id)
        record.file_size = FILE_SIZE_MISSING_SENTINEL
    db_session.flush()

    _run_until_done(db_session)

    root = my_files_root_id(owner)
    assert _placements(db_session, [artifact_id])[artifact_id][:4] == (
        root,
        root,
        [root],
        "lost.md",
    )


@pytest.mark.usefixtures("rollback")
def test_an_ascii_name_that_postgres_equates_with_a_name_there_gets_a_number(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    """Postgres lowers a dotted capital I to "i", and Python does not: the
    unique index refused the move, so each run failed on the same file."""
    owner = make_test_user("backfill_dotted").id
    dotted = _chat_file(db_session, owner, "\u0130.txt", 1)
    plain = _chat_file(db_session, owner, "i.txt", 2)
    assert move_chat_files_to_library(db_session, 1) == 1
    assert move_chat_files_to_library(db_session, 1) == 1
    placements = _placements(db_session, [dotted, plain])
    assert [placements[dotted][3], placements[plain][3]] == [
        "\u0130.txt",
        "i (2).txt",
    ]
