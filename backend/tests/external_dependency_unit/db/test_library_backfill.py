"""backfill_library_rows puts chat artifacts from before the Library into
their owner's My files root, and a second run changes nothing."""

from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.configs.constants import DEFAULT_PERSONA_ID, FileOrigin
from onyx.db.chat import create_chat_session__no_commit
from onyx.db.library_backfill import backfill_library_rows
from onyx.db.library_roots import MY_FILES_ROOT_NAME, my_files_root_id
from onyx.db.models import ChatArtifact, ChatArtifactVersion, FileRecord, LibraryFolder
from onyx.file_store.file_store import FILE_SIZE_MISSING_SENTINEL
from tests.external_dependency_unit.conftest import MakeTestUser

pytestmark = pytest.mark.usefixtures("tenant_context")

_START = datetime(2020, 1, 1, tzinfo=UTC)


@pytest.fixture
def rollback(db_session: Session) -> Generator[None, None, None]:
    yield
    # Nothing commits, so the rows go with the rollback.
    db_session.rollback()


def _artifact(db_session: Session, user_id: UUID, file_name: str, minute: int) -> UUID:
    """An artifact from before the Library: folder_id NULL, two versions
    with no chat and no creator, named only by its file name."""
    chat = create_chat_session__no_commit(
        db_session, "backfill", user_id, DEFAULT_PERSONA_ID
    )
    artifact = ChatArtifact(
        id=uuid4(),
        chat_session_id=chat.id,
        user_id=user_id,
        path=f"/outputs/{file_name}",
        created_at=_START + timedelta(minutes=minute),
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
                artifact_id=artifact.id, version=version, file_id=file_id
            )
        )
    db_session.flush()
    return artifact.id


_Snapshot = dict[
    UUID,
    tuple[
        UUID | None,
        UUID | None,
        list[UUID],
        str | None,
        list[tuple[UUID | None, UUID | None]],
    ],
]


def _snapshot(db_session: Session, artifact_ids: list[UUID]) -> _Snapshot:
    db_session.expire_all()
    snapshot: _Snapshot = {}
    for artifact_id in artifact_ids:
        artifact = db_session.get_one(ChatArtifact, artifact_id)
        versions = db_session.scalars(
            select(ChatArtifactVersion)
            .where(ChatArtifactVersion.artifact_id == artifact_id)
            .order_by(ChatArtifactVersion.version)
        ).all()
        snapshot[artifact_id] = (
            artifact.folder_id,
            artifact.root_id,
            list(artifact.ancestor_ids),
            artifact.name,
            [(v.chat_session_id, v.created_by_user_id) for v in versions],
        )
    return snapshot


def _run_until_done(db_session: Session) -> None:
    # A batch of 2 puts the seeded rows in more than one batch.
    for _ in range(10_000):
        if backfill_library_rows(db_session, batch_size=2) == 0:
            return
    raise AssertionError("the backfill did not finish")


@pytest.mark.usefixtures("rollback")
def test_backfill_twice_gives_the_same_result(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    alice = make_test_user("library_backfill_a").id
    bob = make_test_user("library_backfill_b").id
    first_report = _artifact(db_session, alice, "Report.pdf", 0)
    alice_notes = _artifact(db_session, alice, "notes.txt", 1)
    # The same name in another of Alice's chats clashes in her root.
    second_report = _artifact(db_session, alice, "report.pdf", 2)
    # Bob's root is another folder, so his file keeps its name.
    bob_report = _artifact(db_session, bob, "report.pdf", 3)
    # A Library file whose folder was deleted (folder_id SET NULL) is not
    # from before the Library, so the backfill leaves it.
    orphan = _artifact(db_session, bob, "orphan.txt", 4)
    orphan_root = uuid4()
    orphan_row = db_session.get_one(ChatArtifact, orphan)
    orphan_row.root_id = orphan_root
    orphan_row.ancestor_ids = [orphan_root]
    db_session.flush()
    artifact_ids = [first_report, alice_notes, second_report, bob_report, orphan]
    chats = {
        artifact_id: db_session.get_one(ChatArtifact, artifact_id).chat_session_id
        for artifact_id in artifact_ids
    }

    _run_until_done(db_session)
    first = _snapshot(db_session, artifact_ids)
    _run_until_done(db_session)
    assert backfill_library_rows(db_session, batch_size=100) == 0
    assert _snapshot(db_session, artifact_ids) == first

    for owner in (alice, bob):
        roots = db_session.scalars(
            select(LibraryFolder).where(LibraryFolder.owner_user_id == owner)
        ).all()
        assert [(r.id, r.root_id, r.parent_id, r.name) for r in roots] == [
            (my_files_root_id(owner), my_files_root_id(owner), None, MY_FILES_ROOT_NAME)
        ]

    owners = {
        first_report: alice,
        alice_notes: alice,
        second_report: alice,
        bob_report: bob,
    }
    # Each file gets its effective name; the clash gets " (2)".
    names = {
        first_report: "Report.pdf",
        alice_notes: "notes.txt",
        second_report: "report (2).pdf",
        bob_report: "report.pdf",
    }
    for artifact_id, owner in owners.items():
        root = my_files_root_id(owner)
        assert first[artifact_id] == (
            root,
            root,
            [root],
            names[artifact_id],
            [(chats[artifact_id], owner)] * 2,
        )
    assert first[orphan] == (
        None,
        orphan_root,
        [orphan_root],
        None,
        [(None, None)] * 2,
    )


@pytest.mark.usefixtures("rollback")
def test_a_file_with_no_available_version_takes_its_path_name(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    """Every placed file has a name, also one whose versions are all
    unavailable: the name checks of a folder read only ChatArtifact.name."""
    owner = make_test_user("library_backfill_missing").id
    artifact_id = _artifact(db_session, owner, "lost.md", 0)
    db_session.get_one(ChatArtifact, artifact_id).path = "/outputs/old/lost.md"
    for version in db_session.scalars(
        select(ChatArtifactVersion).where(
            ChatArtifactVersion.artifact_id == artifact_id
        )
    ):
        record = db_session.get_one(FileRecord, version.file_id)
        record.file_size = FILE_SIZE_MISSING_SENTINEL
    db_session.flush()

    _run_until_done(db_session)

    artifact = _snapshot(db_session, [artifact_id])[artifact_id]
    root = my_files_root_id(owner)
    assert artifact[:4] == (root, root, [root], "lost.md")
