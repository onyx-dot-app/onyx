"""Drive group sync lists users' folders, Google groups' members and shared
drives' members in parallel. Each test makes the listings wait for each other
at a barrier, so a sequential crawl breaks the barrier and fails the test."""

import threading
import time
from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from ee.onyx.db.external_perm import ExternalUserGroup
from ee.onyx.external_permissions.google_drive import group_sync
from ee.onyx.external_permissions.models import SyncEntityFailure
from onyx.connectors.google_drive.source_operations import (
    GoogleDriveSourceOperations,
)

_BARRIER_TIMEOUT_SECONDS = 10


def _folder(folder_id: str) -> dict[str, Any]:
    return {
        "id": folder_id,
        "permissions": [
            {"id": f"perm-{folder_id}", "type": "user", "emailAddress": "x@a.com"}
        ],
    }


@patch.object(group_sync, "get_modified_folders")
def test_users_folders_are_crawled_in_parallel(
    mock_get_modified_folders: MagicMock,
) -> None:
    users = ["a@a.com", "b@a.com", "c@a.com"]
    barrier = threading.Barrier(len(users), timeout=_BARRIER_TIMEOUT_SECONDS)

    def _folders(ops: Any, user_email: str) -> Iterator[dict[str, Any]]:  # noqa: ARG001
        barrier.wait()
        yield _folder(f"folder-{user_email}")

    mock_get_modified_folders.side_effect = _folders
    connector = MagicMock()
    connector._get_all_user_emails.return_value = users

    items = list(
        group_sync._get_all_folders(
            google_drive_connector=connector, skip_folders_without_permissions=True
        )
    )

    assert not [item for item in items if isinstance(item, SyncEntityFailure)]
    assert sorted(item.id for item in items) == [f"folder-{u}" for u in users]


@patch.object(group_sync, "get_modified_folders")
def test_failed_crawl_stops_the_other_users_crawls(
    mock_get_modified_folders: MagicMock,
) -> None:
    """When too many users fail, the sync ends at once. A crawl of another
    user that is still running stops at its next folder and does not run on
    until the deadline."""
    endless_crawl_pulls = 0

    def _folders(ops: Any, user_email: str) -> Iterator[dict[str, Any]]:  # noqa: ARG001
        nonlocal endless_crawl_pulls
        if user_email != "endless@a.com":
            raise RuntimeError("drive unavailable")
        # The same folder again and again: every pull after the first is
        # skipped, so this crawl never gives the consumer a folder.
        while True:
            endless_crawl_pulls += 1
            yield _folder("same-folder")

    mock_get_modified_folders.side_effect = _folders
    connector = MagicMock()
    connector._get_all_user_emails.return_value = [
        "endless@a.com",
        "bad-1@a.com",
        "bad-2@a.com",
    ]

    deadline_seconds = 30
    started = time.monotonic()
    with pytest.raises(RuntimeError, match="Too many failed folder fetches"):
        list(
            group_sync._get_all_folders(
                google_drive_connector=connector,
                skip_folders_without_permissions=True,
                deadline=started + deadline_seconds,
            )
        )

    # Without the stop, the endless crawl runs until the deadline.
    assert time.monotonic() - started < deadline_seconds / 2
    assert endless_crawl_pulls > 0


@patch.object(group_sync, "CRAWL_WORKERS", 2)
@patch.object(group_sync, "get_modified_folders")
def test_failed_crawl_starts_no_queued_users(
    mock_get_modified_folders: MagicMock,
) -> None:
    """One worker is held by an endless crawl while the other fails five
    users, which fails the sync. When the endless crawl stops, its worker
    must not start the users still in the queue."""
    bad_users = [f"bad-{i}@a.com" for i in range(5)]
    queued_users = [f"queued-{i}@a.com" for i in range(3)]

    def _folders(ops: Any, user_email: str) -> Iterator[dict[str, Any]]:  # noqa: ARG001
        if user_email in bad_users:
            raise RuntimeError("drive unavailable")
        while True:
            yield _folder("same-folder")

    mock_get_modified_folders.side_effect = _folders
    connector = MagicMock()
    connector._get_all_user_emails.return_value = [
        "endless@a.com",
        *bad_users,
        *queued_users,
    ]

    with pytest.raises(RuntimeError, match="Too many failed folder fetches"):
        list(
            group_sync._get_all_folders(
                google_drive_connector=connector,
                skip_folders_without_permissions=True,
                deadline=time.monotonic() + 30,
            )
        )

    started = {
        call.kwargs["user_email"] for call in mock_get_modified_folders.call_args_list
    }
    assert started.isdisjoint(queued_users)


def test_google_groups_members_are_listed_in_parallel() -> None:
    groups = ["g1@a.com", "g2@a.com", "g3@a.com"]
    barrier = threading.Barrier(len(groups), timeout=_BARRIER_TIMEOUT_SECONDS)

    def _list_group_members(group_email: str) -> Iterator[MagicMock]:
        barrier.wait()
        member = MagicMock()
        member.email = f"member-of-{group_email}"
        yield member

    ops = MagicMock(spec=GoogleDriveSourceOperations)
    ops.list_group_members.side_effect = _list_group_members
    connector = MagicMock()
    connector.ops = ops
    with (
        patch.object(group_sync, "GoogleDriveConnector", return_value=connector),
        patch.object(group_sync, "build_connector_kwargs", return_value={}),
        patch.object(group_sync, "credential_json", return_value={}),
        patch.object(group_sync, "_get_drive_members", return_value={}),
        patch.object(group_sync, "_get_all_google_groups", return_value=set(groups)),
        patch.object(group_sync, "_get_all_folders", return_value=iter([])),
        patch.object(group_sync, "_get_all_domain_users", return_value=[]),
    ):
        items = list(group_sync.gdrive_group_sync("tenant", MagicMock()))

    assert not [item for item in items if isinstance(item, SyncEntityFailure)]
    assert {
        item.id: item.user_emails
        for item in items
        if isinstance(item, ExternalUserGroup)
    } == {group: [f"member-of-{group}"] for group in groups}


def test_shared_drives_members_are_listed_in_parallel() -> None:
    drives = ["drive-1", "drive-2", "drive-3"]
    barrier = threading.Barrier(len(drives), timeout=_BARRIER_TIMEOUT_SECONDS)

    def _list_drive_members(
        drive_id: str,
        use_domain_admin_access: bool,  # noqa: ARG001
    ) -> Iterator[dict[str, str]]:
        barrier.wait()
        yield {"type": "user", "emailAddress": f"member-of-{drive_id}"}

    ops = MagicMock(spec=GoogleDriveSourceOperations)
    ops.get_admin_user.return_value = MagicMock(is_admin=True)
    ops.list_drive_members.side_effect = _list_drive_members
    connector = MagicMock()
    connector.get_all_drive_ids.return_value = set(drives)
    connector.ops = ops

    members = group_sync._get_drive_members(connector, time.monotonic() + 60)

    assert members == {drive: (set(), {f"member-of-{drive}"}) for drive in drives}
