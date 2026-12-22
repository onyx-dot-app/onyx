"""The change log of co-editing and the feed of new versions."""

from collections.abc import Generator
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from onyx.db.chat import delete_chat_artifact_files
from onyx.db.enums import LibraryChangeStatus
from onyx.db.library_changes import (
    PURPOSE_MAX_CHARS,
    FileFeed,
    NewFileChange,
    list_file_feed,
)
from onyx.db.models import (
    ChatArtifactVersion,
    ChatSession,
    FileRecord,
)
from onyx.file_store.file_store import FILE_SIZE_MISSING_SENTINEL
from onyx.library.collab.formats.base import (
    CappedChanges,
    ChangeKind,
    UnitChange,
)
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.db.library_coedit_helpers import (
    CoeditFile,
    add_file_change,
    coedit_file,
    get_file_change,
    save_for_user,
    save_version,
)

pytestmark = pytest.mark.usefixtures("tenant_context", "initialize_file_store")

_CHANGES = (
    UnitChange(
        kind=ChangeKind.CHANGED,
        key="block:2",
        label="Paragraph 2",
        before="old text",
        after="new text",
    ),
    UnitChange(kind=ChangeKind.ADDED, key="block:5", after="added — ünïcode"),
    UnitChange(kind=ChangeKind.REMOVED, key="block:7", before="removed"),
)


@pytest.fixture
def file(
    db_session: Session, make_test_user: MakeTestUser
) -> Generator[CoeditFile, None, None]:
    with coedit_file(db_session, make_test_user("library_changes")) as created:
        yield created


def _new_change(purpose: str | None = "Fix the summary") -> NewFileChange:
    return NewFileChange(
        base_version=1,
        merged_over_version=None,
        status=LibraryChangeStatus.SAVED,
        format_name="markdown",
        purpose=purpose,
        # More changes than the cap kept.
        changes=CappedChanges(changes=_CHANGES, total=40),
    )


def _stored_file_id(db_session: Session, file: CoeditFile, version: int) -> str:
    return db_session.execute(
        select(ChatArtifactVersion.file_id).where(
            ChatArtifactVersion.artifact_id == file.file_id,
            ChatArtifactVersion.version == version,
        )
    ).scalar_one()


def _set_missing(db_session: Session, file: CoeditFile, version: int) -> None:
    db_session.execute(
        update(FileRecord)
        .where(FileRecord.file_id == _stored_file_id(db_session, file, version))
        .values(file_size=FILE_SIZE_MISSING_SENTINEL)
    )
    db_session.commit()


def _versions(feed: FileFeed) -> list[int]:
    return [entry.version for entry in feed.entries]


def test_a_change_row_round_trips_and_goes_with_its_version(
    db_session: Session, file: CoeditFile
) -> None:
    version = save_version(file, b"version 2")
    add_file_change(
        db_session,
        file_id=file.file_id,
        version=version,
        chat_session_id=file.chat_id,
        change=_new_change(purpose="p" * (PURPOSE_MAX_CHARS + 20)),
    )
    db_session.commit()
    # Read the row from the database, not from the session.
    db_session.expire_all()

    stored = get_file_change(db_session, file_id=file.file_id, version=version)
    assert stored is not None
    assert stored.changes == _CHANGES
    assert stored.changes_total == 40
    assert stored.purpose == "p" * PURPOSE_MAX_CHARS
    assert stored.status == LibraryChangeStatus.SAVED
    assert stored.format_name == "markdown"
    assert (stored.base_version, stored.merged_over_version) == (1, None)
    assert stored.chat_session_id == file.chat_id
    assert get_file_change(db_session, file_id=file.file_id, version=1) is None

    # The delete of the stored file removes the version, and its change row.
    delete_chat_artifact_files([_stored_file_id(db_session, file, version)])
    assert get_file_change(db_session, file_id=file.file_id, version=version) is None


def test_feed_of_a_file_with_no_version(db_session: Session) -> None:
    feed = list_file_feed(db_session, file_id=uuid4(), after_version=None, limit=10)
    assert feed == FileFeed(newest_version=None, entries=(), skipped=0)


def test_feed_entries_with_and_without_a_change_row(
    db_session: Session, file: CoeditFile
) -> None:
    for_user = file.owner
    by_onyx_save = save_for_user(
        file,
        b"version 2 is longer",
        for_user,
        chat_session_id=file.chat_id,
        change=_new_change(),
    )
    assert by_onyx_save.version == 2
    assert save_version(file, b"version 3") == 3

    newest_only = list_file_feed(
        db_session, file_id=file.file_id, after_version=None, limit=10
    )
    assert newest_only.newest_version == 3
    assert _versions(newest_only) == [3]
    assert newest_only.skipped == 0

    feed = list_file_feed(db_session, file_id=file.file_id, after_version=1, limit=10)
    assert feed.newest_version == 3
    assert _versions(feed) == [2, 3]
    assert feed.skipped == 0
    by_onyx, by_owner = feed.entries

    assert by_onyx.made_by_onyx
    assert by_onyx.created_by_user_id is None
    assert by_onyx.on_behalf_of_user_id == for_user.id
    assert by_onyx.size == len(b"version 2 is longer")
    assert by_onyx.file_id == _stored_file_id(db_session, file, 2)
    assert by_onyx.change is not None
    assert by_onyx.change.changes == _CHANGES
    assert by_onyx.change.purpose == "Fix the summary"

    assert not by_owner.made_by_onyx
    assert by_owner.created_by_user_id == file.owner.id
    assert by_owner.on_behalf_of_user_id is None
    assert by_owner.restored_from_version is None
    assert by_owner.change is None

    up_to_date = list_file_feed(
        db_session, file_id=file.file_id, after_version=3, limit=10
    )
    assert up_to_date == FileFeed(newest_version=3, entries=(), skipped=0)
    # A viewer whose version is above the newest: its version was deleted.
    ahead = list_file_feed(db_session, file_id=file.file_id, after_version=9, limit=10)
    assert ahead == FileFeed(newest_version=3, entries=(), skipped=0)


def test_feed_limit_keeps_the_newest_versions(
    db_session: Session, file: CoeditFile
) -> None:
    for version in range(2, 6):
        assert save_version(file, f"version {version}".encode()) == version

    feed = list_file_feed(db_session, file_id=file.file_id, after_version=1, limit=2)
    assert feed.newest_version == 5
    assert _versions(feed) == [4, 5]
    assert feed.skipped == 2


def test_feed_skips_a_version_whose_bytes_are_missing(
    db_session: Session, file: CoeditFile
) -> None:
    assert save_version(file, b"version 2") == 2
    assert save_version(file, b"version 3") == 3
    _set_missing(db_session, file, 3)

    feed = list_file_feed(db_session, file_id=file.file_id, after_version=1, limit=10)
    assert feed.newest_version == 2
    assert _versions(feed) == [2]
    assert feed.skipped == 0
    newest_only = list_file_feed(
        db_session, file_id=file.file_id, after_version=None, limit=10
    )
    assert _versions(newest_only) == [2]


def test_feed_limit_with_a_gap_of_missing_versions(
    db_session: Session, file: CoeditFile
) -> None:
    for version in range(2, 8):
        assert save_version(file, f"version {version}".encode()) == version
    for version in (4, 5, 7):
        _set_missing(db_session, file, version)

    feed = list_file_feed(db_session, file_id=file.file_id, after_version=1, limit=2)
    assert feed.newest_version == 6
    assert _versions(feed) == [3, 6]
    assert feed.skipped == 1
    behind_the_gap = list_file_feed(
        db_session, file_id=file.file_id, after_version=6, limit=2
    )
    assert behind_the_gap == FileFeed(newest_version=6, entries=(), skipped=0)


def test_text_that_postgres_cannot_store_is_removed(
    db_session: Session, file: CoeditFile
) -> None:
    version = save_version(file, b"version 2")
    bad = "\x00\ud800"
    change = NewFileChange(
        base_version=1,
        merged_over_version=None,
        status=LibraryChangeStatus.SAVED,
        format_name=f"mark{bad}down",
        # The clip counts the characters that stay.
        purpose=bad + "p" * PURPOSE_MAX_CHARS,
        changes=CappedChanges(
            changes=(
                UnitChange(
                    kind=ChangeKind.CHANGED,
                    # The model refuses a hidden character in a key, and
                    # removes it from a label.
                    key="block:1",
                    label="Para\x00graph",
                    before=f"old{bad}",
                    after=f"{bad}new",
                ),
            ),
            total=1,
        ),
    )
    add_file_change(
        db_session,
        file_id=file.file_id,
        version=version,
        chat_session_id=file.chat_id,
        change=change,
    )
    db_session.commit()
    db_session.expire_all()

    stored = get_file_change(db_session, file_id=file.file_id, version=version)
    assert stored is not None
    assert stored.format_name == "markdown"
    assert stored.purpose == "p" * PURPOSE_MAX_CHARS
    assert stored.changes == (
        UnitChange(
            kind=ChangeKind.CHANGED,
            key="block:1",
            label="Paragraph",
            before="old",
            after="new",
        ),
    )


@pytest.mark.parametrize(
    ("status", "merged_over_version"),
    [(LibraryChangeStatus.MERGED, None), (LibraryChangeStatus.SAVED, 2)],
)
def test_a_change_names_a_merged_over_version_only_when_merged(
    status: LibraryChangeStatus, merged_over_version: int | None
) -> None:
    with pytest.raises(ValidationError):
        NewFileChange(
            base_version=1,
            merged_over_version=merged_over_version,
            status=status,
            format_name="markdown",
            purpose=None,
            changes=CappedChanges(changes=(), total=0),
        )


def test_a_delete_of_the_chat_keeps_the_change_row(
    db_session: Session, file: CoeditFile
) -> None:
    version = save_version(file, b"version 2")
    add_file_change(
        db_session,
        file_id=file.file_id,
        version=version,
        chat_session_id=file.chat_id,
        change=_new_change(),
    )
    db_session.commit()
    db_session.execute(delete(ChatSession).where(ChatSession.id == file.chat_id))
    db_session.commit()
    db_session.expire_all()

    stored = get_file_change(db_session, file_id=file.file_id, version=version)
    assert stored is not None and stored.chat_session_id is None
    assert (
        db_session.scalar(
            select(ChatArtifactVersion.change_units_total).where(
                ChatArtifactVersion.artifact_id == file.file_id,
                ChatArtifactVersion.change_status.is_not(None),
            )
        )
        == 40
    )
