import inspect
import threading
import time
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from ee.onyx.external_permissions.google_drive.group_sync import (
    _get_all_folders,
    _get_all_google_groups,
)
from onyx.connectors.google_drive.source_operations import (
    GoogleDriveSourceOperations,
)


def _folder(folder_id: str) -> dict[str, Any]:
    """A Drive folder payload carrying one non-inherited permission.

    No "permissionDetails" means inherited_from is None, so the permission
    survives the inherited-permission filter and the folder is kept.
    """
    permission_id = f"perm-{folder_id}"
    return {
        "id": folder_id,
        "name": folder_id,
        "permissionIds": [permission_id],
        "permissions": [
            {
                "id": permission_id,
                "type": "user",
                "emailAddress": f"{folder_id}@example.com",
            }
        ],
    }


def _make_connector(user_emails: list[str]) -> MagicMock:
    connector = MagicMock()
    connector.ops = MagicMock(spec=GoogleDriveSourceOperations)
    connector._get_all_user_emails.return_value = user_emails
    return connector


@patch("ee.onyx.external_permissions.google_drive.group_sync.get_modified_folders")
def test_get_all_folders_streams_without_materializing(
    mock_get_modified_folders: MagicMock,
) -> None:
    """Folders must be yielded as they are found, not accumulated into a list.

    Building the full list before returning is what pinned the entire
    folder/permission graph in memory and OOM-killed the heavy worker. Each
    user crawls in parallel, but a crawl waits for the consumer after each
    folder, so the first folder arrives after only a few folders were read.
    """
    assert inspect.isgeneratorfunction(_get_all_folders)

    folders_per_user = 100
    pulled: list[str] = []
    pulled_lock = threading.Lock()

    def counted_folders(ops: Any, user_email: str) -> Any:  # noqa: ARG001
        for i in range(folders_per_user):
            with pulled_lock:
                pulled.append(user_email)
            yield _folder(f"{user_email}-{i}")

    mock_get_modified_folders.side_effect = counted_folders
    users = ["a@example.com", "b@example.com", "c@example.com"]
    connector = _make_connector(users)

    generator = _get_all_folders(
        google_drive_connector=connector, skip_folders_without_permissions=True
    )

    # Merely calling the function must not perform any work.
    assert mock_get_modified_folders.call_count == 0

    next(generator)

    # At most one folder per crawl is waiting for the consumer.
    assert len(pulled) <= 2 * len(users)

    remaining = list(generator)
    assert len(remaining) == len(users) * folders_per_user - 1


@patch("ee.onyx.external_permissions.google_drive.group_sync.get_modified_folders")
def test_get_all_folders_dedupes_across_users(
    mock_get_modified_folders: MagicMock,
) -> None:
    """Every user re-enumerates the whole domain, so the shared seen-set must
    still collapse duplicates now that folders are streamed rather than
    appended to a shared list."""
    mock_get_modified_folders.side_effect = [
        [_folder("shared"), _folder("only-a")],
        [_folder("shared"), _folder("only-b")],
    ]
    connector = _make_connector(["a@example.com", "b@example.com"])

    folder_ids = [
        folder.id
        for folder in _get_all_folders(
            google_drive_connector=connector, skip_folders_without_permissions=True
        )
    ]

    assert sorted(folder_ids) == ["only-a", "only-b", "shared"]


@patch("ee.onyx.external_permissions.google_drive.group_sync.get_modified_folders")
def test_get_all_folders_aborts_after_too_many_user_failures(
    mock_get_modified_folders: MagicMock,
) -> None:
    """Failure accounting must still abort mid-stream. With yield from, the
    per-user exception surfaces when the consumer pulls, so the guard has to
    keep working from inside the generator."""
    mock_get_modified_folders.side_effect = RuntimeError("drive unavailable")
    connector = _make_connector([f"u{i}@example.com" for i in range(4)])

    with pytest.raises(RuntimeError, match="Too many failed folder fetches"):
        list(
            _get_all_folders(
                google_drive_connector=connector,
                skip_folders_without_permissions=True,
            )
        )


@patch("ee.onyx.external_permissions.google_drive.group_sync.get_modified_folders")
def test_get_all_folders_enforces_crawl_deadline(
    mock_get_modified_folders: MagicMock,
) -> None:
    """On large domains the crawl skips almost every folder and yields nothing
    for hours, so consumer-side timeouts (checked between yields) never fire —
    the crawl must enforce its own deadline and fail the sync outright rather
    than being swallowed by the per-user failure accounting."""

    def endless_folders(**_kwargs: Any) -> Any:
        i = 0
        while True:
            i += 1
            yield _folder(f"f{i}")

    mock_get_modified_folders.side_effect = endless_folders
    connector = _make_connector(["a@example.com", "b@example.com"])

    expired_deadline = time.monotonic() - 1
    with pytest.raises(TimeoutError, match="group sync exceeded"):
        list(
            _get_all_folders(
                google_drive_connector=connector,
                skip_folders_without_permissions=True,
                deadline=expired_deadline,
            )
        )


def test_group_enumeration_enforces_sync_deadline() -> None:
    """The groups phase materializes the full group list before anything
    yields, so it must check the shared sync deadline itself."""

    def endless_groups() -> Any:
        i = 0
        while True:
            i += 1
            yield f"group-{i}@example.com"

    ops = MagicMock(spec=GoogleDriveSourceOperations)
    ops.list_groups.side_effect = endless_groups
    with pytest.raises(TimeoutError, match="group sync exceeded"):
        _get_all_google_groups(ops=ops, deadline=time.monotonic() - 1)
