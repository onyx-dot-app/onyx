from typing import Any
from unittest.mock import MagicMock

from onyx.connectors.field_policy import FieldClass, FieldPolicy, ScopeInclude
from onyx.connectors.models import Document
from onyx.connectors.outline.config import OutlineConnectorConfig
from onyx.connectors.outline.connector import OutlineConnector

_COLLECTIONS = [
    {
        "id": "col-1",
        "name": "Engineering",
        "description": "Engineering docs",
        "createdAt": "2026-01-01T00:00:00.000Z",
        "updatedAt": "2026-01-05T00:00:00.000Z",
    },
    {
        "id": "col-2",
        "name": "Product",
        "description": "Product docs",
        "createdAt": "2026-01-01T00:00:00.000Z",
        "updatedAt": "2026-01-10T00:00:00.000Z",
    },
]

_DOCUMENTS = [
    {
        "id": "doc-1",
        "title": "Architecture",
        "text": "System architecture",
        "collectionId": "col-1",
        "createdAt": "2026-01-02T00:00:00.000Z",
        "updatedAt": "2026-01-06T00:00:00.000Z",
    },
    {
        "id": "doc-2",
        "title": "Roadmap",
        "text": "Q1 roadmap",
        "collectionId": "col-2",
        "createdAt": "2026-01-02T00:00:00.000Z",
        "updatedAt": "2026-01-11T00:00:00.000Z",
    },
]


def _make_connector(
    collections: list[str] | None = None,
    batch_size: int = 50,
    collections_data: list[dict[str, Any]] | None = None,
    documents_data: list[dict[str, Any]] | None = None,
) -> tuple[OutlineConnector, MagicMock]:
    connector = OutlineConnector(collections=collections, batch_size=batch_size)
    connector.load_credentials(
        {
            "outline_api_token": "test-token",
            "outline_base_url": "https://outline.example.com",
        }
    )

    all_collections = _COLLECTIONS if collections_data is None else collections_data
    all_documents = _DOCUMENTS if documents_data is None else documents_data

    def fake_post(endpoint: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
        payload = data or {}
        offset = int(payload.get("offset", 0))
        limit = int(payload.get("limit", batch_size))

        if endpoint == "collections.list":
            return {"data": all_collections[offset : offset + limit]}

        if endpoint == "documents.list":
            collection_id = payload.get("collectionId")
            items = (
                [d for d in all_documents if d.get("collectionId") == collection_id]
                if collection_id is not None
                else all_documents
            )
            return {"data": items[offset : offset + limit]}

        raise AssertionError(f"Unexpected endpoint: {endpoint}")

    mock_post = MagicMock(side_effect=fake_post)
    assert connector.outline_client is not None
    connector.outline_client.post = mock_post  # type: ignore[method-assign]
    return connector, mock_post


def _flatten_docs(batches: Any) -> list[Document]:
    docs: list[Document] = []
    for batch in batches:
        for item in batch:
            assert isinstance(item, Document)
            docs.append(item)
    return docs


def test_outline_config_normalizes_collections() -> None:
    cfg = OutlineConnectorConfig.model_validate(
        {"collections": [" Product ", "engineering", "Product", "   "]}
    )
    assert cfg.collections == ["Product", "engineering"]

    empty_cfg = OutlineConnectorConfig.model_validate({})
    assert empty_cfg.collections is None

    field_info = OutlineConnectorConfig.model_fields["collections"]
    policy = next(m for m in field_info.metadata if isinstance(m, FieldPolicy))
    assert policy.field_class == FieldClass.SCOPE
    assert policy.scope == ScopeInclude(empty_means_all=True)


def test_outline_connector_without_collection_filter_indexes_all() -> None:
    connector, _ = _make_connector(collections=None)
    docs = _flatten_docs(connector.load_from_state())
    assert {d.id for d in docs} == {
        "outline_collection__col-1",
        "outline_collection__col-2",
        "outline_document__doc-1",
        "outline_document__doc-2",
    }


def test_outline_connector_empty_collections_list_indexes_all() -> None:
    connector, _ = _make_connector(collections=[])
    docs = _flatten_docs(connector.load_from_state())
    assert {d.id for d in docs} == {
        "outline_collection__col-1",
        "outline_collection__col-2",
        "outline_document__doc-1",
        "outline_document__doc-2",
    }


def test_outline_connector_filters_by_collection_name_case_insensitive() -> None:
    connector, mock_post = _make_connector(collections=["engineering"])
    docs = _flatten_docs(connector.load_from_state())

    assert {d.id for d in docs} == {
        "outline_collection__col-1",
        "outline_document__doc-1",
    }
    doc_calls = [
        call for call in mock_post.call_args_list if call.args[0] == "documents.list"
    ]
    assert len(doc_calls) == 1
    assert doc_calls[0].kwargs["data"]["collectionId"] == "col-1"


def test_outline_connector_filters_by_collection_id() -> None:
    connector, mock_post = _make_connector(collections=["col-2"])
    docs = _flatten_docs(connector.load_from_state())

    assert {d.id for d in docs} == {
        "outline_collection__col-2",
        "outline_document__doc-2",
    }
    doc_calls = [
        call for call in mock_post.call_args_list if call.args[0] == "documents.list"
    ]
    assert len(doc_calls) == 1
    assert doc_calls[0].kwargs["data"]["collectionId"] == "col-2"


def test_outline_connector_unmatched_collection_skips_documents() -> None:
    connector, mock_post = _make_connector(collections=["DoesNotExist"])
    docs = _flatten_docs(connector.load_from_state())

    assert docs == []
    assert all(call.args[0] == "collections.list" for call in mock_post.call_args_list)


def test_outline_connector_poll_source_combines_collection_and_time_filter() -> None:
    connector, _ = _make_connector(collections=["Engineering"])
    # 2026-01-05T12:00:00Z -> 2026-01-07T00:00:00Z includes doc-1 (Jan 6)
    # but excludes col-1 (Jan 5 00:00) and any col-2 docs.
    start = 1767614400.0
    end = 1767744000.0
    docs = _flatten_docs(connector.poll_source(start, end))

    assert [d.id for d in docs] == ["outline_document__doc-1"]


def test_outline_connector_pagination_with_collection_filter() -> None:
    extra_docs = [
        *_DOCUMENTS,
        {
            "id": "doc-3",
            "title": "Runbook",
            "text": "Ops runbook",
            "collectionId": "col-1",
            "createdAt": "2026-01-03T00:00:00.000Z",
            "updatedAt": "2026-01-07T00:00:00.000Z",
        },
    ]
    connector, _ = _make_connector(
        collections=["Engineering"],
        batch_size=1,
        documents_data=extra_docs,
    )
    docs = _flatten_docs(connector.load_from_state())

    assert {d.id for d in docs} == {
        "outline_collection__col-1",
        "outline_document__doc-1",
        "outline_document__doc-3",
    }
