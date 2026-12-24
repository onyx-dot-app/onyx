import json
import logging
import traceback
from datetime import datetime, timezone
from io import BytesIO
from typing import Any
from unittest.mock import MagicMock

import pytest

from onyx.connectors.file import connector as file_connector
from onyx.connectors.file import metadata
from onyx.connectors.file.connector import FileProcessingError, LocalFileConnector
from onyx.connectors.file.metadata import file_document_id
from onyx.connectors.models import Document, SlimDocument
from onyx.db.models import FileRecord

_UPLOADED_AT = datetime(2026, 1, 2, tzinfo=timezone.utc)
_EMBEDDED_TIMESTAMP = datetime(2025, 8, 5, tzinfo=timezone.utc)


def _connector(
    monkeypatch: pytest.MonkeyPatch,
    timestamp: Any,
    custom_id: str | None,
) -> LocalFileConnector:
    payloads = {
        "first-file": (
            "first.txt",
            (
                "#ONYX_METADATA="
                + json.dumps({"doc_updated_at": timestamp})
                + "\nFirst file body"
            ).encode(),
        ),
        "next-file": ("next.txt", b'#ONYX_METADATA={"title":"Next"}\nNext file body'),
    }
    if custom_id:
        payloads["meta-file"] = (
            ".onyx_metadata.json",
            json.dumps({"first.txt": {"id": custom_id}}).encode(),
        )

    records = {
        file_id: FileRecord(
            file_id=file_id,
            display_name=name,
            file_type="text/plain",
            file_size=len(contents),
            created_at=_UPLOADED_AT,
        )
        for file_id, (name, contents) in payloads.items()
    }
    store = MagicMock()
    store.read_file_record.side_effect = lambda file_id: records[file_id]
    store.read_file.side_effect = lambda file_id, **_kwargs: BytesIO(
        payloads[file_id][1]
    )
    monkeypatch.setattr(file_connector, "get_default_file_store", lambda: store)
    monkeypatch.setattr(metadata, "get_default_file_store", lambda: store)
    monkeypatch.setattr(
        "onyx.file_processing.extract_file_text.get_unstructured_api_key",
        lambda: None,
    )
    return LocalFileConnector(
        file_locations=["first-file", "next-file"],
        zip_metadata_file_id="meta-file" if custom_id else None,
    )


def _index(connector: LocalFileConnector) -> list[Document]:
    return [
        doc
        for batch in connector.load_from_state()
        for doc in batch
        if isinstance(doc, Document)
    ]


def _prune_ids(connector: LocalFileConnector) -> set[str]:
    return {
        doc.id
        for batch in connector.retrieve_all_slim_docs()
        for doc in batch
        if isinstance(doc, SlimDocument)
    }


@pytest.mark.parametrize("timestamp", ["not-a-date", 123])
@pytest.mark.parametrize("custom_id", [None, "external-document-id"])
def test_indexing_skips_file_with_invalid_embedded_timestamp(
    monkeypatch: pytest.MonkeyPatch, timestamp: Any, custom_id: str | None
) -> None:
    connector = _connector(monkeypatch, timestamp, custom_id)
    (doc,) = _index(connector)
    assert doc.id == file_document_id("next-file", None)
    assert doc.title == "Next"
    assert doc.doc_updated_at == _UPLOADED_AT


@pytest.mark.parametrize("timestamp", ["not-a-date", 123])
@pytest.mark.parametrize("custom_id", [None, "external-document-id"])
def test_prune_listing_preserves_id_of_file_with_invalid_embedded_timestamp(
    monkeypatch: pytest.MonkeyPatch, timestamp: Any, custom_id: str | None
) -> None:
    connector = _connector(monkeypatch, timestamp, custom_id)
    assert _prune_ids(connector) == {
        file_document_id("first-file", custom_id),
        file_document_id("next-file", None),
    }


def test_valid_embedded_timestamp_and_missing_timestamp_fallback_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connector = _connector(
        monkeypatch, _EMBEDDED_TIMESTAMP.isoformat(), "external-document-id"
    )
    first, second = _index(connector)
    assert first.id == "external-document-id"
    assert first.doc_updated_at == _EMBEDDED_TIMESTAMP
    assert second.doc_updated_at == _UPLOADED_AT
    assert _prune_ids(connector) == {first.id, second.id}


def test_unexpected_metadata_processing_error_is_not_swallowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connector = _connector(monkeypatch, "not-a-date", None)
    original = file_connector.process_onyx_metadata

    def unexpected_error(value: dict[str, Any]) -> Any:
        if "doc_updated_at" in value:
            raise RuntimeError("unexpected metadata failure")
        return original(value)

    monkeypatch.setattr(file_connector, "process_onyx_metadata", unexpected_error)
    with pytest.raises(RuntimeError, match="unexpected metadata failure"):
        _index(connector)
    with pytest.raises(RuntimeError, match="unexpected metadata failure"):
        _prune_ids(connector)


@pytest.mark.parametrize("prune", [False, True])
def test_invalid_embedded_timestamp_value_not_in_warning_logs(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, prune: bool
) -> None:
    invalid_timestamp = "not-a-date synthetic-private-marker"
    connector = _connector(monkeypatch, invalid_timestamp, "external-document-id")
    with caplog.at_level(logging.WARNING, logger=file_connector.logger.logger.name):
        if prune:
            assert _prune_ids(connector) == {
                "external-document-id",
                file_document_id("next-file", None),
            }
        else:
            (doc,) = _index(connector)
            assert doc.id == file_document_id("next-file", None)
    assert invalid_timestamp not in caplog.text
    assert "Invalid embedded metadata" in caplog.text


def test_invalid_metadata_processing_error_omits_raw_value_from_traceback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    invalid_timestamp = "not-a-date synthetic-private-marker"
    connector = _connector(monkeypatch, invalid_timestamp, "external-document-id")
    with pytest.raises(FileProcessingError) as error:
        connector._process_stored_file(
            "first-file", connector._load_zip_metadata(strict=True), fail_on_error=True
        )
    assert error.value.document_id == "external-document-id"
    assert invalid_timestamp not in "".join(traceback.format_exception(error.value))
    assert "Invalid embedded metadata" in str(error.value)
