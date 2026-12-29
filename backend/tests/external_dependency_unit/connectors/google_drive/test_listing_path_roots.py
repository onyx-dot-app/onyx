"""A stub's folder path starts at its shared drive or at the user's My Drive.
The listing builds paths on the one thread that hands out files, so it takes
the drive names from drives.list and the root ids from the impersonation
check, and reads a value again only when they did not give it."""

import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable
from typing import Any

import pytest

from onyx.connectors.google_drive import doc_conversion
from onyx.connectors.google_drive.connector import GoogleDriveConnector
from onyx.connectors.google_drive.models import (
    DriveListingPayload,
    GoogleSharedDrive,
)
from onyx.connectors.google_drive.source_operations import (
    GoogleDriveHttpError,
    GoogleDriveRefreshError,
)
from tests.external_dependency_unit.connectors.google_drive.conftest import MockDrive
from tests.external_dependency_unit.connectors.google_drive.test_checkpointed_slim_listing import (
    _Listing,
    list_with_resume,
)
from tests.external_dependency_unit.connectors.google_drive.test_checkpointed_slim_listing import (
    listing_mode as listing_mode,
)


class _PathReads:
    """Counts the reads that `_listed_folder_path` makes, by drive or user.
    The listing threads read at the same time, so the mark is per thread."""

    def __init__(
        self, connector: GoogleDriveConnector, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self.names: Counter[str] = Counter()
        self.roots: Counter[str] = Counter()
        path_thread_ids: set[int] = set()
        build_path = connector._listed_folder_path
        read_name = connector.ops.get_shared_drive_name
        read_root = connector.ops.get_root_folder_id

        def path(*args: Any) -> list[str] | None:
            path_thread_ids.add(threading.get_ident())
            try:
                return build_path(*args)
            finally:
                path_thread_ids.discard(threading.get_ident())

        def name(*, user_email: str, drive_id: str) -> str | None:
            if threading.get_ident() in path_thread_ids:
                self.names[drive_id] += 1
            return read_name(user_email=user_email, drive_id=drive_id)

        def root(*, user_email: str) -> str:
            if threading.get_ident() in path_thread_ids:
                self.roots[user_email] += 1
            return read_root(user_email=user_email)

        monkeypatch.setattr(connector, "_listed_folder_path", path)
        monkeypatch.setattr(connector.ops, "get_shared_drive_name", name)
        monkeypatch.setattr(connector.ops, "get_root_folder_id", root)


def _payloads(listing: _Listing) -> list[DriveListingPayload]:
    payloads = [stub.listing_payload for stub in listing.stubs]
    assert payloads
    return [p for p in payloads if isinstance(p, DriveListingPayload)]


def _assert_paths_match_conversion(
    connector: GoogleDriveConnector, listing: _Listing
) -> None:
    """Each stored path is the path that conversion builds with its own reads.
    A stub that came before one of its folders has no path."""
    doc_conversion._folder_cache.clear()
    stored = [p for p in _payloads(listing) if p.folder_path is not None]
    assert any((p.drive_file or {}).get("driveId") for p in stored)
    assert any(p.folder_path and p.folder_path[0] == "My Drive" for p in stored)
    for payload in stored:
        drive_file = payload.drive_file
        assert drive_file is not None
        assert payload.folder_path == doc_conversion.build_folder_path(
            drive_file,
            connector.ops,
            payload.retriever_email,
            path_readers=payload.reader_emails,
        )


def _edit_named_drives(
    connector: GoogleDriveConnector,
    monkeypatch: pytest.MonkeyPatch,
    edit: Callable[[GoogleSharedDrive], GoogleSharedDrive],
) -> None:
    list_named = connector.ops.list_named_drives

    def edited(**kwargs: Any) -> Iterable[GoogleSharedDrive]:
        return (edit(drive) for drive in list_named(**kwargs))

    monkeypatch.setattr(connector.ops, "list_named_drives", edited)


def test_paths_need_no_read_of_a_name_or_root_the_run_has(
    mock_drive: MockDrive, monkeypatch: pytest.MonkeyPatch
) -> None:
    connector = mock_drive.build_connector()
    reads = _PathReads(connector, monkeypatch)

    listing = list_with_resume(connector)

    assert listing.failures == []
    assert (reads.names, reads.roots) == ({}, {})
    _assert_paths_match_conversion(connector, listing)


def test_a_drive_listed_with_no_name_is_read_once(
    mock_drive: MockDrive, monkeypatch: pytest.MonkeyPatch
) -> None:
    connector = mock_drive.build_connector()
    _edit_named_drives(
        connector, monkeypatch, lambda drive: drive.model_copy(update={"name": ""})
    )
    reads = _PathReads(connector, monkeypatch)

    listing = list_with_resume(connector)

    assert len(reads.names) == 2
    assert set(reads.names.values()) == {1}
    _assert_paths_match_conversion(connector, listing)


@pytest.mark.parametrize("name_now", ["Renamed", None])
def test_a_drive_renamed_or_removed_in_the_run_keeps_one_name(
    mock_drive: MockDrive, monkeypatch: pytest.MonkeyPatch, name_now: str | None
) -> None:
    """Each path of the run has the name from the start of the listing. The
    drive's node is read after the listing, so a rename reaches it."""
    connector = mock_drive.build_connector()
    names = connector._get_all_drive_names()
    monkeypatch.setattr(
        connector.ops, "get_shared_drive_name", lambda **_kwargs: name_now
    )

    listing = list_with_resume(connector)

    path_names = {
        (drive_id, payload.folder_path[0])
        for payload in _payloads(listing)
        if (drive_id := (payload.drive_file or {}).get("driveId"))
        and payload.folder_path
    }
    assert path_names == set(names.items())
    node_names = {
        node.display_name for node in listing.nodes if node.raw_node_id in names
    }
    assert node_names == {name_now or "Drive"}


@pytest.mark.usefixtures("listing_mode")
def test_a_resume_in_a_new_process_gives_the_same_paths(
    mock_drive: MockDrive, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first call is an attempt of the version before: its checkpoint has
    no drive names. A new connector, with empty caches, finishes the listing."""
    first = mock_drive.build_connector()
    end = time.time()
    output = first.retrieve_slim_docs_from_checkpoint(
        0, end, first.build_dummy_checkpoint()
    )
    while True:
        try:
            next(output)
        except StopIteration as stop:
            checkpoint = stop.value
            break
    assert checkpoint.has_more
    assert checkpoint.listing is not None
    checkpoint.listing.drive_names = {}

    connector = mock_drive.build_connector()
    monkeypatch.setattr(connector, "build_dummy_checkpoint", lambda: checkpoint)
    reads = _PathReads(connector, monkeypatch)
    listing = list_with_resume(connector)

    assert set(reads.names.values()) <= {1}
    assert set(reads.roots.values()) <= {1}
    _assert_paths_match_conversion(connector, listing)


def test_a_user_that_cannot_be_impersonated_gives_no_root(
    mock_drive: MockDrive, monkeypatch: pytest.MonkeyPatch
) -> None:
    connector = mock_drive.build_connector()
    broken = next(
        email
        for email in connector._get_all_user_emails()
        if email != connector.primary_admin_email
    )
    read_root = connector.ops.get_root_folder_id
    can_list = connector.ops.can_list_drive

    def can_list_drive(*, user_email: str, drive_id: str) -> bool:
        return user_email != broken and can_list(
            user_email=user_email, drive_id=drive_id
        )

    def root(*, user_email: str) -> str:
        if user_email == broken:
            raise GoogleDriveRefreshError("unauthorized_client")
        return read_root(user_email=user_email)

    monkeypatch.setattr(connector.ops, "can_list_drive", can_list_drive)
    monkeypatch.setattr(connector.ops, "get_root_folder_id", root)

    listing = list_with_resume(connector)

    assert len(listing.failures) == 1
    assert broken not in connector._my_drive_root_id_cache
    assert all(p.retriever_email != broken for p in _payloads(listing))
    _assert_paths_match_conversion(connector, listing)


def test_a_denied_drive_list_fails_the_listing(
    mock_drive: MockDrive, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the drives, the listing would look complete and lack them."""
    connector = mock_drive.build_connector()

    def denied(**_kwargs: Any) -> Iterable[GoogleSharedDrive]:
        raise GoogleDriveHttpError(
            status_code=403, reasons=(), access_denied=True, message="denied"
        )

    monkeypatch.setattr(connector.ops, "list_named_drives", denied)

    with pytest.raises(GoogleDriveHttpError):
        list_with_resume(connector)
