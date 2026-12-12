from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from dropbox.files import FileMetadata

from onyx.connectors.dropbox.connector import DropboxConnector
from onyx.connectors.models import Document

NOW = datetime(2026, 6, 15, 12, tzinfo=timezone.utc)
LAST_MONTH = NOW - timedelta(days=30)


def _poll_last_hour(
    client_modified: datetime, server_modified: datetime
) -> list[Document]:
    entry = FileMetadata(
        name="report.txt",
        id="id:abc",
        rev="0123456789abcdef",
        size=4,
        path_lower="/report.txt",
        path_display="/report.txt",
        # The SDK gives naive UTC times.
        client_modified=client_modified.replace(tzinfo=None),
        server_modified=server_modified.replace(tzinfo=None),
    )
    connector = DropboxConnector()
    client = MagicMock()
    client.files_list_folder.return_value = SimpleNamespace(
        entries=[entry], has_more=False
    )
    client.files_download.return_value = (None, SimpleNamespace(content=b"text"))
    client.sharing_list_shared_links.return_value.links = [
        SimpleNamespace(url="https://www.dropbox.com/s/report.txt")
    ]
    connector.dropbox_client = client

    with patch(
        "onyx.connectors.dropbox.connector.extract_file_text", return_value="text"
    ):
        return [
            doc
            for batch in connector.poll_source(
                (NOW - timedelta(hours=1)).timestamp(), NOW.timestamp()
            )
            for doc in batch
            if isinstance(doc, Document)
        ]


def test_poll_indexes_a_new_upload_with_an_old_client_time() -> None:
    docs = _poll_last_hour(client_modified=LAST_MONTH, server_modified=NOW)

    assert [doc.id for doc in docs] == ["doc:id:abc"]
    assert docs[0].doc_updated_at == NOW


def test_poll_skips_a_file_that_did_not_change_in_dropbox() -> None:
    assert _poll_last_hour(client_modified=NOW, server_modified=LAST_MONTH) == []
