"""HTTP tests for POST /library/files and the version routes."""

from collections.abc import Callable
from uuid import UUID

from onyx.db.library_types import OnConflict
from onyx.server.features.library.models import (
    LibraryFileView,
    LibraryVersionView,
    NameTakenOutcome,
    Rejected,
    Uploaded,
)
from tests.integration.common_utils.managers.file import FileManager
from tests.integration.common_utils.managers.library import LibraryManager
from tests.integration.common_utils.test_models import DATestUser
from tests.integration.tests.library.conftest import LibraryDrive

_TEXT = b"# Quarterly notes\n\nRevenue went up.\n"


def test_upload(drive: LibraryDrive) -> None:
    uploaded = drive.upload("notes.md", _TEXT)

    assert uploaded.name == "notes.md"
    assert uploaded.folder_id == drive.root_id
    assert uploaded.newest_version == 1
    assert uploaded.size == len(_TEXT)
    assert uploaded.origin_chat_id is None
    children = LibraryManager.get_children(drive.root_id, drive.owner)
    assert [child.id for child in children.items] == [uploaded.id]


def test_name_taken_asks(drive: LibraryDrive) -> None:
    first = drive.upload("notes.md", _TEXT)

    outcome = LibraryManager.upload_file(
        drive.root_id, "NOTES.md", b"other", drive.owner, on_conflict=OnConflict.ASK
    )

    assert isinstance(outcome, NameTakenOutcome), outcome
    assert outcome.existing.id == first.id
    assert outcome.existing.newest_version == 1
    assert LibraryManager.get_children(drive.root_id, drive.owner).total_items == 1


def test_replace_vs_keep_both(drive: LibraryDrive) -> None:
    first = drive.upload("notes.md", _TEXT)

    kept = drive.upload("notes.md", b"second", on_conflict=OnConflict.KEEP_BOTH)
    assert kept.id != first.id
    assert kept.name == "notes (2).md"
    assert kept.newest_version == 1

    replaced = drive.upload("notes.md", b"third!", on_conflict=OnConflict.REPLACE)
    assert replaced.id == first.id
    assert replaced.name == "notes.md"
    assert replaced.newest_version == 2
    assert replaced.size == len(b"third!")
    versions = LibraryManager.get_versions(first.id, drive.owner)
    assert [version.version for version in versions] == [2, 1]
    assert all(version.created_by is not None for version in versions)
    assert LibraryManager.get_children(drive.root_id, drive.owner).total_items == 2


def test_blocked_type_rejected(drive: LibraryDrive) -> None:
    outcome = LibraryManager.upload_file(
        drive.root_id, "tool.exe", bytes(range(256)) * 16, drive.owner
    )

    assert isinstance(outcome, Rejected), outcome
    assert outcome.reason
    assert LibraryManager.get_children(drive.root_id, drive.owner).total_items == 0


def test_upload_to_a_folder_of_another_user_is_not_found(
    drive: LibraryDrive, user_factory: Callable[[], DATestUser]
) -> None:
    response = LibraryManager.upload_file_response(
        drive.root_id, "notes.md", _TEXT, user_factory()
    )
    assert response.status_code == 404
    assert response.json()["error_code"] == "NOT_FOUND"
    assert LibraryManager.get_children(drive.root_id, drive.owner).total_items == 0


def _new_version(
    drive: LibraryDrive, file_id: UUID, content: bytes, expected_version: int
) -> LibraryFileView:
    outcome = LibraryManager.upload_version(
        file_id, content, expected_version, drive.owner
    )
    assert isinstance(outcome, Uploaded), outcome
    drive.file_ids.append(outcome.file.file_id)
    return outcome.file


def test_new_version_and_stale_expected_version(drive: LibraryDrive) -> None:
    first = drive.upload("notes.md", _TEXT)

    second = _new_version(drive, first.id, b"second", expected_version=1)
    assert second.id == first.id
    assert second.name == "notes.md"
    assert second.newest_version == 2
    assert second.size == len(b"second")

    stale = LibraryManager.upload_version_response(
        first.id, b"late edit", 1, drive.owner, name="other.md"
    )
    assert stale.status_code == 409, stale.text
    body = stale.json()
    assert body["current_version"] == 2
    assert LibraryFileView.model_validate(body["current"]).id == first.id
    assert LibraryVersionView.model_validate(body["newest"]).version == 2

    # The extension gives the file's type, so a version keeps it.
    other_type = LibraryManager.upload_version(
        first.id, b"plain text", 2, drive.owner, name="notes.txt"
    )
    assert isinstance(other_type, Rejected), other_type
    versions = LibraryManager.get_versions(first.id, drive.owner)
    assert [version.version for version in versions] == [2, 1]


def test_restore_adds_a_new_top_version(drive: LibraryDrive) -> None:
    first = drive.upload("notes.md", _TEXT)
    _new_version(drive, first.id, b"second", expected_version=1)

    restored = LibraryManager.restore_version(first.id, 1, 2, drive.owner)
    drive.file_ids.append(restored.file_id)

    assert restored.id == first.id
    assert restored.name == "notes.md"
    assert restored.newest_version == 3
    assert restored.size == len(_TEXT)
    content = FileManager.fetch_uploaded_file(restored.file_id, drive.owner)
    assert content == _TEXT
    versions = LibraryManager.get_versions(first.id, drive.owner)
    assert [version.version for version in versions] == [3, 2, 1]
    assert versions[0].created_by is not None
    assert versions[0].created_by.id == UUID(drive.owner.id)

    response = LibraryManager.restore_version_response(first.id, 1, 2, drive.owner)
    assert response.status_code == 409
    assert response.json()["current_version"] == 3


def test_another_user_cannot_upload_a_version_or_restore(
    drive: LibraryDrive, user_factory: Callable[[], DATestUser]
) -> None:
    first = drive.upload("notes.md", _TEXT)
    other = user_factory()

    upload = LibraryManager.upload_version_response(first.id, b"x", 1, other)
    restore = LibraryManager.restore_version_response(first.id, 1, 1, other)

    for response in (upload, restore):
        assert response.status_code == 404
        assert response.json()["error_code"] == "NOT_FOUND"
    assert LibraryManager.get_file(first.id, drive.owner).newest_version == 1
