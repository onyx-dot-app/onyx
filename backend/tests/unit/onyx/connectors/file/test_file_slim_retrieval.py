from contextlib import nullcontext
from io import BytesIO
from unittest.mock import patch

import pytest

from onyx.background.celery.celery_utils import extract_ids_from_runnable_connector
from onyx.connectors.file.connector import LocalFileConnector
from onyx.connectors.file.metadata import ZipMetadataError
from onyx.connectors.models import Document, SlimDocument
from onyx.db.file_record import FileRecordNotFoundError
from onyx.db.models import FileRecord

MODULE = "onyx.connectors.file.connector"


def test_file_slim_lists_the_indexed_ids_without_reading_file_contents() -> None:
    records = [
        FileRecord(file_id=file_id, display_name=name, file_size=size)
        for file_id, name, size in [
            ("one", "dir/first.txt", 20),
            ("two", "other.pdf", 10),
            ("three", "plain.txt", 42),
            ("four", "empty.png", 0),
            ("five", "unsupported.unknown", 5),
        ]
    ]
    connector = LocalFileConnector(
        [r.file_id for r in records] + ["one"],
        zip_metadata_file_id="manifest",
    )
    with (
        patch(f"{MODULE}.get_session_with_current_tenant", return_value=nullcontext()),
        patch(
            f"{MODULE}.get_filerecords_by_file_ids", return_value=records
        ) as read_records,
        patch("onyx.connectors.file.metadata.get_default_file_store") as store,
        patch(f"{MODULE}.get_default_file_store") as originals,
    ):
        store.return_value.read_file.return_value = BytesIO(
            b'{"first.txt":{"id":"shared"},"other.pdf":{"id":"shared"}}'
        )
        result = extract_ids_from_runnable_connector(connector, connector_type="file")
        assert result.raw_id_to_parent == {
            "FILE_CONNECTOR__three": None,
            "shared": None,
        }
        read_records.assert_called_once()
        originals.assert_not_called()
        store.return_value.read_file.assert_called_once_with(
            file_id="manifest", mode="b"
        )


def test_unknown_membership_aborts_file_pruning() -> None:
    connector = LocalFileConnector(["one"], zip_metadata_file_id="manifest")
    with patch("onyx.connectors.file.metadata.get_default_file_store") as store:
        store.return_value.read_file.side_effect = OSError("unavailable")
        empty = LocalFileConnector([], zip_metadata_file_id="obsolete")
        assert list(empty.retrieve_all_slim_docs()) == []
        store.assert_not_called()
        with pytest.raises(ZipMetadataError):
            list(connector.retrieve_all_slim_docs())
    with (
        patch(f"{MODULE}.get_session_with_current_tenant", return_value=nullcontext()),
        patch(f"{MODULE}.get_filerecords_by_file_ids", return_value=[]),
        pytest.raises(FileRecordNotFoundError),
    ):
        list(LocalFileConnector(["one"]).retrieve_all_slim_docs())


@pytest.mark.parametrize("metadata", [{}, {"sample.txt": {"id": "custom"}}])
def test_slim_id_matches_content_indexing(metadata: dict[str, dict[str, str]]) -> None:
    record = FileRecord(
        file_id="upload",
        display_name="sample.txt",
        file_size=10,
        file_type="text/plain",
    )
    connector = LocalFileConnector([record.file_id], zip_metadata=metadata)
    with (
        patch(f"{MODULE}.get_session_with_current_tenant", return_value=nullcontext()),
        patch(f"{MODULE}.get_filerecords_by_file_ids", return_value=[record]),
        patch(f"{MODULE}.get_default_file_store") as store,
        patch(
            "onyx.file_processing.extract_file_text.get_unstructured_api_key",
            return_value=None,
        ),
    ):
        store.return_value.read_file_record.return_value = record
        store.return_value.read_file.return_value = BytesIO(b"sample text")
        (full,) = [d for batch in connector.load_from_state() for d in batch]
        (slim,) = [d for batch in connector.retrieve_all_slim_docs() for d in batch]
        assert isinstance(full, Document)
        assert isinstance(slim, SlimDocument)
        assert slim.id == full.id
        store.return_value.read_file.assert_called_once()
