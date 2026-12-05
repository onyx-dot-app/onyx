"""Targeted reindex reads a file the admin cannot read as a user known to
read it, and then as every user."""

from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import pytest

from onyx.cache.factory import get_cache_backend
from onyx.connectors.google_drive import connector as connector_module
from onyx.connectors.google_drive.connector import GoogleDriveConnector
from onyx.connectors.google_drive.file_retrieval import DriveFileFieldType
from onyx.connectors.google_drive.models import (
    DriveBatchResult,
    DriveListingState,
    RetrievedDriveFile,
)
from onyx.connectors.google_drive.source_operations import GoogleDriveHttpError
from onyx.connectors.models import (
    ConnectorFailure,
    ConnectorStopSignal,
    Document,
    DocumentFailure,
    HierarchyNode,
)
from tests.external_dependency_unit.connectors.google_drive.conftest import MockDrive


def _link(file_id: str) -> str:
    return f"https://drive.google.com/file/d/{file_id}/view?usp=drivesdk"


def _file_unreadable_by_admin(
    mock_drive: MockDrive,
) -> tuple[str, list[str], list[str]]:
    """A content file the admin cannot read, its readers, and the other
    users. The file has a reader and, where the corpus allows, a non-reader."""
    summary = mock_drive.client.get("/_mock/corpus/summary").json()
    admin: str = summary["admin_email"]
    users: list[str] = summary["user_emails"]
    found: tuple[str, list[str], list[str]] | None = None
    for file_id in sorted(mock_drive.content_file_ids()):
        described: dict[str, Any] = mock_drive.client.get(
            f"/_mock/corpus/files/{file_id}"
        ).json()
        readers: list[str] = described["readers"]
        if admin in readers or not readers:
            continue
        others = [u for u in users if u not in readers and u != admin]
        found = (file_id, readers, others)
        if others:
            return found
    if found is None:
        raise AssertionError("The corpus has no file that only non-admins read")
    return found


def _reindex(
    connector: GoogleDriveConnector,
    link: str,
    hints: list[str] | None,
    in_scope: bool = True,
) -> list[Document | ConnectorFailure]:
    failure = ConnectorFailure(
        failed_document=DocumentFailure(
            document_id=link,
            document_link=link,
            reader_hints=hints,
            in_connector_scope=in_scope,
        ),
        failure_message="earlier failure",
    )
    return [
        item
        for item in connector.reindex([failure])
        if isinstance(item, (Document, ConnectorFailure))
    ]


# A file no user can read: every read of it is a 404.
_MISSING_FILE_ID = "no-such-file-id"


@pytest.fixture
def connector(mock_drive: MockDrive) -> Iterator[GoogleDriveConnector]:
    """A connector whose remembered fallback readers start and end empty."""
    built = mock_drive.build_connector()
    get_cache_backend().delete(built._fallback_readers_key)
    yield built
    get_cache_backend().delete(built._fallback_readers_key)


def test_reindex_reads_as_a_hinted_reader(
    mock_drive: MockDrive, connector: GoogleDriveConnector
) -> None:
    file_id, readers, _ = _file_unreadable_by_admin(mock_drive)
    outside = "someone@elsewhere.example"

    results = _reindex(connector, _link(file_id), [outside, readers[0].upper()])

    assert [type(r) for r in results] == [Document]
    # The hint read it: the every-user fallback did not run.
    assert connector._remembered_fallback_readers() == []


def test_reindex_tries_hinted_readers_in_order(
    mock_drive: MockDrive, connector: GoogleDriveConnector
) -> None:
    """A hinted user who cannot read the file passes it to the next one."""
    file_id, readers, non_readers = _file_unreadable_by_admin(mock_drive)
    if not non_readers:
        raise AssertionError("No file has both a reader and a non-reader")

    results = _reindex(connector, _link(file_id), [non_readers[0], readers[0]])

    assert [type(r) for r in results] == [Document]
    assert connector._remembered_fallback_readers() == []


def test_reindex_skips_a_reader_it_cannot_impersonate(
    mock_drive: MockDrive, connector: GoogleDriveConnector
) -> None:
    """A hinted user of the domain that cannot be impersonated passes the file
    to the next one, and a file nobody reads keeps a read error, not the
    impersonation error."""
    file_id, readers, _ = _file_unreadable_by_admin(mock_drive)
    domain = readers[0].rsplit("@", 1)[-1]
    gone = f"former-employee@{domain}"

    found = _reindex(connector, _link(file_id), [gone, readers[0]])
    missed = _reindex(connector, _link(_MISSING_FILE_ID), [gone])

    assert [type(r) for r in found] == [Document]
    assert len(missed) == 1
    failure = missed[0]
    assert isinstance(failure, ConnectorFailure)
    assert isinstance(failure.exception, GoogleDriveHttpError)
    assert failure.exception.access_denied


def test_reindex_reads_outside_the_connector_scope_only_as_the_admin(
    mock_drive: MockDrive, connector: GoogleDriveConnector
) -> None:
    """A retry can name any document. One the connector never listed is read
    only as the admin: no hinted reader and no fallback."""
    file_id, readers, _ = _file_unreadable_by_admin(mock_drive)

    results = _reindex(connector, _link(file_id), [readers[0]], in_scope=False)

    assert [type(r) for r in results] == [ConnectorFailure]
    failure = results[0]
    assert isinstance(failure, ConnectorFailure)
    # Only the admin was tried, so the message does not claim every user was.
    assert failure.failure_message.startswith("Failed to retrieve file")
    assert connector._remembered_fallback_readers() == []


def test_reindex_falls_back_to_every_user(
    mock_drive: MockDrive, connector: GoogleDriveConnector
) -> None:
    """A file with no known reader is read as each user until one can, and
    that user is tried first next time."""
    file_id, readers, _ = _file_unreadable_by_admin(mock_drive)

    results = _reindex(connector, _link(file_id), None)

    assert [type(r) for r in results] == [Document]
    remembered = connector._remembered_fallback_readers()
    assert len(remembered) == 1 and remembered[0] in readers
    assert connector._fallback_readers()[0] == remembered[0]


def test_reindex_reports_a_file_no_user_reads(
    connector: GoogleDriveConnector,
) -> None:
    for hints in (None, ["someone@elsewhere.example"]):
        results = _reindex(connector, _link(_MISSING_FILE_ID), hints)

        assert len(results) == 1
        failure = results[0]
        assert isinstance(failure, ConnectorFailure)
        assert "No user of the domain could read the file" in failure.failure_message
        assert failure.failed_document is not None
        assert failure.failed_document.reader_hints == hints
    assert connector._remembered_fallback_readers() == []


def test_a_stop_signal_during_a_hinted_read_stops_the_reindex(
    mock_drive: MockDrive,
) -> None:
    """A stop is not a read error of one user: it ends the reindex."""
    file_id, readers, _ = _file_unreadable_by_admin(mock_drive)
    connector = mock_drive.build_connector()
    admin = connector.primary_admin_email
    read_batch = connector_module.get_files_by_web_view_links_batch

    def read_or_stop(
        ops: Any, user_email: str, links: list[str], field_type: Any
    ) -> Any:
        if user_email != admin:
            raise ConnectorStopSignal("stop")
        return read_batch(ops, user_email, links, field_type)

    with (
        patch.object(
            connector_module,
            "get_files_by_web_view_links_batch",
            side_effect=read_or_stop,
        ),
        pytest.raises(ConnectorStopSignal),
    ):
        _reindex(connector, _link(file_id), [readers[0]])


def test_reindex_steps_share_their_folders(
    mock_drive: MockDrive, connector: GoogleDriveConnector
) -> None:
    """The steps of one reindex share a parent checkpoint, so a folder an
    earlier step yielded is not yielded again: a later reader that cannot see
    the folder's parent would yield it with none."""
    admin = mock_drive.client.get("/_mock/corpus/summary").json()["admin_email"]
    by_parent: dict[str, list[str]] = {}
    for file_id in sorted(mock_drive.content_file_ids()):
        described: dict[str, Any] = mock_drive.client.get(
            f"/_mock/corpus/files/{file_id}"
        ).json()
        if admin not in described["readers"]:
            continue
        for parent in (described["file"].get("parents") or [])[:1]:
            by_parent.setdefault(parent, []).append(file_id)
    pair = next((files[:2] for files in by_parent.values() if len(files) >= 2), None)
    if pair is None:
        raise AssertionError("No folder holds two files the admin reads")
    read = connector._read_links_as(
        admin, [_link(f) for f in pair], DriveFileFieldType.STANDARD
    )
    first, second = (
        [RetrievedDriveFile(drive_file=read.files[_link(f)], user_email=admin)]
        for f in pair
    )
    parents = connector.build_dummy_checkpoint()
    parents.listing = DriveListingState(window_t0=0, window_t1=0)

    def node_ids(files: list[RetrievedDriveFile]) -> set[str]:
        return {
            item.raw_node_id
            for item in connector._convert_reindexed_files(files, parents, False)
            if isinstance(item, HierarchyNode)
        }

    first_nodes = node_ids(first)

    assert first_nodes
    assert not node_ids(second) & first_nodes


def _rate_limited() -> GoogleDriveHttpError:
    return GoogleDriveHttpError(
        status_code=429,
        reasons=("rateLimitExceeded",),
        access_denied=False,
        message="HTTP 429",
    )


@pytest.mark.parametrize("limited_reads", [1, 2], ids=["recovers", "stays-limited"])
def test_fallback_asks_a_rate_limited_user_again(
    mock_drive: MockDrive, connector: GoogleDriveConnector, limited_reads: int
) -> None:
    """A user whose read failed for a rate limit says nothing about the file.
    That user goes again after the others, and a file still unread reports
    the rate limit, not that no user could read it."""
    file_id, readers, _ = _file_unreadable_by_admin(mock_drive)
    read_batch = connector_module.get_files_by_web_view_links_batch
    reads: dict[str, int] = {}

    def read_or_limit(
        ops: Any, user_email: str, links: list[str], field_type: Any
    ) -> DriveBatchResult:
        if user_email in readers:
            reads[user_email] = reads.get(user_email, 0) + 1
            if reads[user_email] <= limited_reads:
                return DriveBatchResult(
                    errors={link: _rate_limited() for link in links}
                )
        return read_batch(ops, user_email, links, field_type)

    with patch.object(
        connector_module,
        "get_files_by_web_view_links_batch",
        side_effect=read_or_limit,
    ):
        results = _reindex(connector, _link(file_id), None)

    assert all(count == 2 for count in reads.values())
    if limited_reads == 1:
        assert [type(r) for r in results] == [Document]
        return
    assert len(results) == 1
    failure = results[0]
    assert isinstance(failure, ConnectorFailure)
    assert "could not be asked" in failure.failure_message
    assert isinstance(failure.exception, GoogleDriveHttpError)
    assert failure.exception.rate_limited
