"""Targeted reindex reads a file the admin cannot read as a user known to
read it."""

from typing import Any
from unittest.mock import patch

import pytest

from onyx.connectors.google_drive import connector as connector_module
from onyx.connectors.google_drive.connector import GoogleDriveConnector
from onyx.connectors.google_drive.source_operations import GoogleDriveHttpError
from onyx.connectors.models import (
    ConnectorFailure,
    ConnectorStopSignal,
    Document,
    DocumentFailure,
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


def test_reindex_reads_as_a_hinted_reader(mock_drive: MockDrive) -> None:
    file_id, readers, _ = _file_unreadable_by_admin(mock_drive)
    connector = mock_drive.build_connector()
    outside = "someone@elsewhere.example"

    results = _reindex(connector, _link(file_id), [outside, readers[0].upper()])

    assert [type(r) for r in results] == [Document]


def test_reindex_without_a_reader_fails(mock_drive: MockDrive) -> None:
    file_id, _, _ = _file_unreadable_by_admin(mock_drive)
    connector = mock_drive.build_connector()

    for hints in (None, ["someone@elsewhere.example"]):
        results = _reindex(connector, _link(file_id), hints)

        assert len(results) == 1
        failure = results[0]
        assert isinstance(failure, ConnectorFailure)
        assert failure.failed_document is not None
        assert failure.failed_document.reader_hints == hints


def test_reindex_tries_hinted_readers_in_order(mock_drive: MockDrive) -> None:
    """A hinted user who cannot read the file passes it to the next one."""
    file_id, readers, non_readers = _file_unreadable_by_admin(mock_drive)
    if not non_readers:
        raise AssertionError("No file has both a reader and a non-reader")
    connector = mock_drive.build_connector()

    results = _reindex(connector, _link(file_id), [non_readers[0], readers[0]])

    assert [type(r) for r in results] == [Document]


def test_reindex_skips_a_reader_it_cannot_impersonate(mock_drive: MockDrive) -> None:
    """A hinted user of the domain that cannot be impersonated passes the file
    to the next one, and a file nobody reads keeps the admin's error."""
    file_id, readers, _ = _file_unreadable_by_admin(mock_drive)
    domain = readers[0].rsplit("@", 1)[-1]
    gone = f"former-employee@{domain}"
    connector = mock_drive.build_connector()

    found = _reindex(connector, _link(file_id), [gone, readers[0]])
    missed = _reindex(connector, _link(file_id), [gone])

    assert [type(r) for r in found] == [Document]
    assert len(missed) == 1
    failure = missed[0]
    assert isinstance(failure, ConnectorFailure)
    assert isinstance(failure.exception, GoogleDriveHttpError)
    assert failure.exception.access_denied


def test_reindex_ignores_hints_outside_the_connector_scope(
    mock_drive: MockDrive,
) -> None:
    """A retry can name any document. One the connector never listed is read
    only as the admin."""
    file_id, readers, _ = _file_unreadable_by_admin(mock_drive)
    connector = mock_drive.build_connector()

    results = _reindex(connector, _link(file_id), [readers[0]], in_scope=False)

    assert [type(r) for r in results] == [ConnectorFailure]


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
