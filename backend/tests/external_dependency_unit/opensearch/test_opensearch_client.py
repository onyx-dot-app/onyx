"""External dependency unit tests for OpenSearchIndexClient.

These tests assume OpenSearch is running and test all implemented methods
using real schemas, pipelines, and search queries from the codebase.
"""

import re
import time
import uuid
from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock

import pytest
from opensearchpy import ConflictError, NotFoundError
from opensearchpy.helpers import BulkIndexError

import onyx.document_index.opensearch.client as client_module
from onyx.access.models import DocumentAccess
from onyx.access.utils import prefix_user_email
from onyx.configs.constants import DocumentSource
from onyx.context.search.models import IndexFilters, TimeRange
from onyx.db.enums import VectorQuantization
from onyx.document_index.interfaces import TenantState
from onyx.document_index.opensearch.client import (
    OpenSearchDocumentMissingError,
    OpenSearchIndexClient,
    OpenSearchIndexError,
    OpenSearchServerSideTimeout,
    OpenSearchUpdateError,
    wait_for_opensearch_with_timeout,
)
from onyx.document_index.opensearch.constants import (
    DEFAULT_MAX_CHUNK_SIZE,
    HybridSearchNormalizationPipeline,
    OpenSearchSearchType,
)
from onyx.document_index.opensearch.index_reclaim import (
    ReclaimOutcome,
    reclaim_index_data,
)
from onyx.document_index.opensearch.opensearch_document_index import (
    generate_opensearch_filtered_access_control_list,
)
from onyx.document_index.opensearch.schema import (
    ACCESS_CONTROL_LIST_FIELD_NAME,
    CONTENT_FIELD_NAME,
    TENANT_ID_FIELD_NAME,
    DocumentChunk,
    DocumentChunkWithoutVectors,
    DocumentSchema,
    get_opensearch_doc_chunk_id,
)
from onyx.document_index.opensearch.search import (
    DocumentQuery,
    get_min_max_normalization_pipeline_name_and_config,
    get_normalization_pipeline_name_and_config,
    get_zscore_normalization_pipeline_name_and_config,
)
from onyx.document_index.opensearch.tenant_chunks import (
    CHUNK_INDEX_NAME_PREFIX,
    count_tenant_chunks,
    delete_tenant_chunks,
    list_chunk_index_names,
)
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA

_PUBLIC_DOCUMENT_ACCESS = DocumentAccess.build(
    user_emails=[],
    user_groups=[],
    external_user_emails=[],
    external_user_group_ids=[],
    is_public=True,
)


def _patch_global_tenant_state(monkeypatch: pytest.MonkeyPatch, state: bool) -> None:
    """Patches MULTI_TENANT wherever necessary for this test file.

    Args:
        monkeypatch: The test instance's monkeypatch instance, used for
            patching.
        state: The intended state of MULTI_TENANT.
    """
    monkeypatch.setattr("shared_configs.configs.MULTI_TENANT", state)
    monkeypatch.setattr("onyx.document_index.opensearch.schema.MULTI_TENANT", state)


def _patch_hybrid_search_normalization_pipeline(
    monkeypatch: pytest.MonkeyPatch, pipeline: HybridSearchNormalizationPipeline
) -> None:
    """
    Patches HYBRID_SEARCH_NORMALIZATION_PIPELINE wherever necessary for this
    test file.
    """
    monkeypatch.setattr(
        "onyx.document_index.opensearch.constants.HYBRID_SEARCH_NORMALIZATION_PIPELINE",
        pipeline,
    )
    monkeypatch.setattr(
        "onyx.document_index.opensearch.search.HYBRID_SEARCH_NORMALIZATION_PIPELINE",
        pipeline,
    )


def _patch_opensearch_match_highlights_disabled(
    monkeypatch: pytest.MonkeyPatch, disabled: bool
) -> None:
    """
    Patches OPENSEARCH_MATCH_HIGHLIGHTS_DISABLED wherever necessary for this
    test file.
    """
    monkeypatch.setattr(
        "onyx.configs.app_configs.OPENSEARCH_MATCH_HIGHLIGHTS_DISABLED",
        disabled,
    )
    monkeypatch.setattr(
        "onyx.document_index.opensearch.search.OPENSEARCH_MATCH_HIGHLIGHTS_DISABLED",
        disabled,
    )


def _create_test_document_chunk(
    document_id: str,
    content: str,
    tenant_state: TenantState,
    chunk_index: int = 0,
    content_vector: list[float] | None = None,
    title: str | None = None,
    hidden: bool = False,
    document_access: DocumentAccess = _PUBLIC_DOCUMENT_ACCESS,
    source_type: DocumentSource = DocumentSource.FILE,
    last_updated: datetime | None = None,
    created_at: datetime | None = None,
    user_projects: list[int] | None = None,
    document_sets: list[str] | None = None,
) -> DocumentChunk:
    if content_vector is None:
        # Generate dummy vector - 128 dimensions for fast testing.
        content_vector = [0.1] * 128

    return DocumentChunk(
        document_id=document_id,
        chunk_index=chunk_index,
        title=title,
        content=content,
        content_vector=content_vector,
        source_type=source_type.value,
        metadata_list=None,
        last_updated=last_updated,
        created_at=created_at,
        public=document_access.is_public,
        access_control_list=generate_opensearch_filtered_access_control_list(
            document_access
        ),
        hidden=hidden,
        global_boost=0,
        semantic_identifier="Test semantic identifier",
        image_file_id=None,
        source_links=None,
        blurb="Test blurb",
        doc_summary="Test doc summary",
        chunk_context="Test chunk context",
        document_sets=document_sets,
        user_projects=user_projects,
        primary_owners=None,
        secondary_owners=None,
        tenant_id=tenant_state,
    )


def _generate_test_vector(base_value: float = 0.1, dimension: int = 128) -> list[float]:
    """Generates a test vector with slight variations.

    We round to eliminate floating point precision errors when comparing chunks
    for equality.
    """
    return [round(base_value + (i * 0.001), 5) for i in range(dimension)]


@pytest.fixture(scope="module")
def opensearch_available() -> None:
    """Verifies OpenSearch is running, skips all tests if not."""
    if not wait_for_opensearch_with_timeout():
        pytest.fail("OpenSearch is not available.")


@pytest.fixture(scope="function")
def test_client(
    opensearch_available: None,  # noqa: ARG001
) -> Generator[OpenSearchIndexClient, None, None]:
    """Creates an OpenSearch client for testing with automatic cleanup."""
    test_index_name = f"test_index_{uuid.uuid4().hex[:8]}"
    client = OpenSearchIndexClient(index_name=test_index_name)

    yield client  # Test runs here.

    # Cleanup after test completes.
    try:
        client.delete_index()
    except Exception:
        pass
    finally:
        client.close()


@pytest.fixture(scope="function")
def search_pipeline(test_client: OpenSearchIndexClient) -> Generator[None, None, None]:
    """Creates a search pipeline for testing with automatic cleanup."""
    min_max_normalization_pipeline_name, min_max_normalization_pipeline_config = (
        get_min_max_normalization_pipeline_name_and_config()
    )
    zscore_normalization_pipeline_name, zscore_normalization_pipeline_config = (
        get_zscore_normalization_pipeline_name_and_config()
    )
    test_client.create_search_pipeline(
        pipeline_id=min_max_normalization_pipeline_name,
        pipeline_body=min_max_normalization_pipeline_config,
    )
    test_client.create_search_pipeline(
        pipeline_id=zscore_normalization_pipeline_name,
        pipeline_body=zscore_normalization_pipeline_config,
    )
    yield  # Test runs here.
    try:
        test_client.delete_search_pipeline(
            pipeline_id=min_max_normalization_pipeline_name,
        )
        test_client.delete_search_pipeline(
            pipeline_id=zscore_normalization_pipeline_name,
        )
    except Exception:
        pass


class TestOpenSearchClient:
    """Tests for OpenSearchIndexClient."""

    def test_create_index(self, test_client: OpenSearchIndexClient) -> None:
        """Tests creating an index with a real schema."""
        # Precondition.
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=True
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()

        # Under test.
        # Should not raise.
        test_client.create_index(mappings=mappings, settings=settings)

        # Postcondition.
        # Verify index exists.
        assert test_client.validate_index(expected_mappings=mappings) is True

    def test_delete_existing_index(self, test_client: OpenSearchIndexClient) -> None:
        """Tests deleting an existing index returns True."""
        # Precondition.
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=True
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        # Under test.
        # Delete should return True.
        result = test_client.delete_index()

        # Postcondition.
        assert result is True
        assert test_client.validate_index(expected_mappings=mappings) is False

    def test_delete_nonexistent_index(self, test_client: OpenSearchIndexClient) -> None:
        """Tests deleting a nonexistent index returns False."""
        # Under test.
        # Don't create index, just try to delete.
        result = test_client.delete_index()

        # Postcondition.
        assert result is False

    def test_index_exists(self, test_client: OpenSearchIndexClient) -> None:
        """Tests checking if an index exists."""
        # Precondition.
        # Index should not exist before creation.
        assert test_client.index_exists() is False

        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=True
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()

        test_client.create_index(mappings=mappings, settings=settings)

        # Under test and postcondition.
        # Index should exist after creation.
        assert test_client.index_exists() is True

    def test_validate_index(self, test_client: OpenSearchIndexClient) -> None:
        """Tests validating an index."""
        # Precondition.
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=True
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()

        # Under test and postcondition.
        # Should return False before creation.
        assert test_client.validate_index(expected_mappings=mappings) is False

        # Precondition.
        # Create index.
        test_client.create_index(mappings=mappings, settings=settings)

        # Under test and postcondition.
        # Should return True after creation.
        assert test_client.validate_index(expected_mappings=mappings) is True

    def test_put_mapping_idempotent(self, test_client: OpenSearchIndexClient) -> None:
        """Tests put_mapping with same schema is idempotent."""
        # Precondition.
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=True
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        # Under test.
        # Applying the same mappings again should succeed.
        test_client.put_mapping(mappings)

        # Postcondition.
        # Index should still be valid.
        assert test_client.validate_index(expected_mappings=mappings)

    def test_put_mapping_adds_new_field(
        self, test_client: OpenSearchIndexClient
    ) -> None:
        """Tests put_mapping successfully adds new fields to existing index."""
        # Precondition.
        # Create index with minimal schema (just required fields).
        initial_mappings = {
            "dynamic": "strict",
            "properties": {
                "document_id": {"type": "keyword"},
                "chunk_index": {"type": "integer"},
                "content": {"type": "text"},
                "content_vector": {
                    "type": "knn_vector",
                    "dimension": 128,
                    "method": {
                        "name": "hnsw",
                        "space_type": "cosinesimil",
                        "engine": "lucene",
                        "parameters": {"ef_construction": 512, "m": 16},
                    },
                },
            },
        }
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=initial_mappings, settings=settings)

        # Under test.
        # Add a new field using put_mapping.
        updated_mappings = {
            "properties": {
                "document_id": {"type": "keyword"},
                "chunk_index": {"type": "integer"},
                "content": {"type": "text"},
                "content_vector": {
                    "type": "knn_vector",
                    "dimension": 128,
                    "method": {
                        "name": "hnsw",
                        "space_type": "cosinesimil",
                        "engine": "lucene",
                        "parameters": {"ef_construction": 512, "m": 16},
                    },
                },
                # New field
                "new_test_field": {"type": "keyword"},
            },
        }
        # Should not raise.
        test_client.put_mapping(updated_mappings)

        # Postcondition.
        # Validate the new schema includes the new field.
        assert test_client.validate_index(expected_mappings=updated_mappings)

    def test_put_mapping_fails_on_type_change(
        self, test_client: OpenSearchIndexClient
    ) -> None:
        """Tests put_mapping fails when trying to change existing field type."""
        # Precondition.
        initial_mappings = {
            "dynamic": "strict",
            "properties": {
                "document_id": {"type": "keyword"},
                "test_field": {"type": "keyword"},
            },
        }
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=initial_mappings, settings=settings)

        # Under test and postcondition.
        # Try to change test_field type from keyword to text.
        conflicting_mappings = {
            "properties": {
                "document_id": {"type": "keyword"},
                "test_field": {"type": "text"},  # Changed from keyword to text
            },
        }
        # Should raise because field type cannot be changed.
        with pytest.raises(Exception, match="mapper|illegal_argument_exception"):
            test_client.put_mapping(conflicting_mappings)

    def test_put_mapping_on_nonexistent_index(
        self, test_client: OpenSearchIndexClient
    ) -> None:
        """Tests put_mapping on non-existent index raises an error."""
        # Precondition.
        # Index does not exist yet.
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=True
        )

        # Under test and postcondition.
        with pytest.raises(Exception, match="index_not_found_exception|404"):
            test_client.put_mapping(mappings)

    def test_create_duplicate_index(self, test_client: OpenSearchIndexClient) -> None:
        """Tests creating an index twice raises an error."""
        # Precondition.
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=True
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        # Create once - should succeed.
        test_client.create_index(mappings=mappings, settings=settings)

        # Under test and postcondition.
        # Create again - should raise.
        with pytest.raises(Exception, match="already exists"):
            test_client.create_index(mappings=mappings, settings=settings)

    def test_update_settings(self, test_client: OpenSearchIndexClient) -> None:
        """Tests updating index settings on an existing index."""
        # Precondition.
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=True
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)
        # Assert that the current number of replicas is not the desired test
        # number we are updating to.
        test_num_replicas = 0
        current_settings, _ = test_client.get_settings()
        assert current_settings["index"]["number_of_replicas"] != f"{test_num_replicas}"

        # Under test.
        # Should not raise. number_of_replicas is a dynamic setting that can be
        # changed without closing the index.
        test_client.update_settings(
            settings={"index": {"number_of_replicas": test_num_replicas}}
        )

        # Postcondition.
        current_settings, _ = test_client.get_settings()
        assert current_settings["index"]["number_of_replicas"] == f"{test_num_replicas}"

    def test_update_settings_on_nonexistent_index(
        self, test_client: OpenSearchIndexClient
    ) -> None:
        """Tests updating settings on a nonexistent index raises an error."""
        # Under test and postcondition.
        with pytest.raises(Exception, match="index_not_found_exception|404"):
            test_client.update_settings(settings={"index": {"number_of_replicas": 0}})

    def test_get_settings(self, test_client: OpenSearchIndexClient) -> None:
        """Tests getting index settings."""
        # Precondition.
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=True
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        # Under test.
        current_settings, _ = test_client.get_settings()

        # Postcondition.
        assert "index" in current_settings
        # These are always present for any index.
        assert "number_of_shards" in current_settings["index"]
        assert "number_of_replicas" in current_settings["index"]
        assert current_settings["index"]["provided_name"] == test_client._index_name

    def test_get_settings_on_nonexistent_index(
        self, test_client: OpenSearchIndexClient
    ) -> None:
        """Tests getting settings on a nonexistent index raises an error."""
        # Under test and postcondition.
        with pytest.raises(Exception, match="index_not_found_exception|404"):
            test_client.get_settings()

    def test_close_and_open_index(self, test_client: OpenSearchIndexClient) -> None:
        """Tests closing and reopening an index."""
        # Precondition.
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=True
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        # Under test.
        # Closing should not raise.
        test_client.close_index()

        # Postcondition.
        # Searches on a closed index should fail.
        with pytest.raises(Exception, match="index_closed_exception|closed"):
            test_client.search_for_document_ids(
                body={"_source": False, "query": {"match_all": {}}}
            )

        # Under test.
        # Reopening should not raise.
        test_client.open_index()

        # Postcondition.
        # Searches should work again after reopening.
        result = test_client.search_for_document_ids(
            body={"_source": False, "query": {"match_all": {}}}
        )
        assert result == []

    def test_close_nonexistent_index(self, test_client: OpenSearchIndexClient) -> None:
        """Tests closing a nonexistent index raises an error."""
        # Under test and postcondition.
        with pytest.raises(Exception, match="index_not_found_exception|404"):
            test_client.close_index()

    def test_open_nonexistent_index(self, test_client: OpenSearchIndexClient) -> None:
        """Tests opening a nonexistent index raises an error."""
        # Under test and postcondition.
        with pytest.raises(Exception, match="index_not_found_exception|404"):
            test_client.open_index()

    def test_create_and_delete_search_pipeline(
        self, test_client: OpenSearchIndexClient
    ) -> None:
        """Tests creating and deleting a search pipeline."""
        # Precondition.
        pipeline_name, pipeline_config = get_normalization_pipeline_name_and_config()

        # Under test and postcondition.
        # Should not raise.
        test_client.create_search_pipeline(
            pipeline_id=pipeline_name,
            pipeline_body=pipeline_config,
        )

        # Under test and postcondition.
        # Should not raise.
        test_client.delete_search_pipeline(pipeline_id=pipeline_name)

    def test_index_document(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Tests indexing a document."""
        # Precondition.
        _patch_global_tenant_state(monkeypatch, False)
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=tenant_state.multitenant
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        doc = _create_test_document_chunk(
            document_id="test-doc-1",
            chunk_index=0,
            content="Test content for indexing",
            tenant_state=tenant_state,
        )

        # Under test and postcondition.
        # Should not raise.
        test_client.index_document(document=doc, tenant_state=tenant_state)
        # Should not raise if we supply update_if_exists.
        test_client.index_document(
            document=doc, tenant_state=tenant_state, update_if_exists=True
        )

    def test_bulk_index_documents(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Tests bulk indexing documents."""
        # Precondition.
        _patch_global_tenant_state(monkeypatch, False)
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=tenant_state.multitenant
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        docs = [
            _create_test_document_chunk(
                document_id=f"test-doc-{i}",
                chunk_index=i,
                content=f"Test content for indexing {i}",
                tenant_state=tenant_state,
            )
            for i in range(500)
        ]

        # Under test and postcondition.
        # Should not raise.
        test_client.bulk_index_documents(documents=docs, tenant_state=tenant_state)
        # Should not raise if we supply update_if_exists.
        test_client.bulk_index_documents(
            documents=docs, tenant_state=tenant_state, update_if_exists=True
        )

    def test_index_duplicate_document(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Tests indexing a duplicate document raises an error."""
        # Precondition.
        _patch_global_tenant_state(monkeypatch, False)
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=tenant_state.multitenant
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        doc = _create_test_document_chunk(
            document_id="test-doc-duplicate",
            chunk_index=0,
            content="Duplicate test",
            tenant_state=tenant_state,
        )

        # Index once - should succeed.
        test_client.index_document(document=doc, tenant_state=tenant_state)

        # Under test and postcondition.
        # Index again - should raise.
        with pytest.raises(ConflictError, match="already exists"):
            test_client.index_document(document=doc, tenant_state=tenant_state)

    def test_bulk_index_duplicate_documents(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """
        Tests bulk indexing documents that already exist raises BulkIndexError
        when ``update_if_exists`` is False.

        With ``update_if_exists=False`` the function uses ``_op_type=create``,
        and opensearchpy's ``bulk`` is called with raise_on_error=True, so any
        per-doc conflict surfaces as a BulkIndexError.
        """
        # Precondition.
        _patch_global_tenant_state(monkeypatch, False)
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=tenant_state.multitenant
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        docs = [
            _create_test_document_chunk(
                document_id="test-doc-bulk-dup",
                chunk_index=i,
                content=f"Duplicate content {i}",
                tenant_state=tenant_state,
            )
            for i in range(5)
        ]

        # Bulk index once - should succeed.
        test_client.bulk_index_documents(documents=docs, tenant_state=tenant_state)

        # Under test and postcondition.
        # Bulk index the same docs again without update_if_exists - should
        # raise.
        with pytest.raises(BulkIndexError) as exc_info:
            test_client.bulk_index_documents(documents=docs, tenant_state=tenant_state)
        # The message carries counts by error type; the raw items stay on .errors.
        assert "5x op=create status=409 type=version_conflict_engine_exception" in str(
            exc_info.value
        )
        assert len(exc_info.value.errors) == 5

        # Sanity check: passing update_if_exists=True does not raise.
        test_client.bulk_index_documents(
            documents=docs, tenant_state=tenant_state, update_if_exists=True
        )

    def test_bulk_index_documents_raises_on_success_count_mismatch(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """
        Tests that bulk_index_documents raises OpenSearchIndexError when
        OpenSearch reports no errors but the number of successful operations
        does not match the number of requested documents.
        """
        # Precondition.
        _patch_global_tenant_state(monkeypatch, False)
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=tenant_state.multitenant
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        docs = [
            _create_test_document_chunk(
                document_id="test-doc-count-mismatch",
                chunk_index=i,
                content=f"Content {i}",
                tenant_state=tenant_state,
            )
            for i in range(3)
        ]

        # Patch ``bulk`` to claim success but report fewer than requested.
        def fake_bulk(
            client: Any,  # noqa: ARG001
            actions: Any,  # noqa: ARG001
            **kwargs: Any,  # noqa: ARG001
        ) -> tuple[int, list[dict[str, Any]]]:
            return (1, [])

        monkeypatch.setattr(client_module, "bulk", fake_bulk)

        # Under test and postcondition.
        with pytest.raises(OpenSearchIndexError, match="does not match"):
            test_client.bulk_index_documents(documents=docs, tenant_state=tenant_state)

    def test_bulk_index_splits_a_large_batch_by_size(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A small AWS managed domain refuses a request above 10 MiB."""
        # Precondition.
        _patch_global_tenant_state(monkeypatch, False)
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        test_client.create_index(
            mappings=DocumentSchema.get_document_schema(
                vector_dimension=128, multitenant=tenant_state.multitenant
            ),
            settings=DocumentSchema.get_index_settings_based_on_environment(),
        )
        access = DocumentAccess.build(
            user_emails=[],
            user_groups=[],
            external_user_emails=[
                f"reader{i}@{'long-domain' * 5}.com" for i in range(5_000)
            ],
            external_user_group_ids=[],
            is_public=False,
        )

        def make_chunks(content: str, count: int) -> list[DocumentChunk]:
            return [
                _create_test_document_chunk(
                    document_id="shared-with-many",
                    chunk_index=i,
                    content=content,
                    tenant_state=tenant_state,
                    document_access=access,
                )
                for i in range(count)
            ]

        def count_by_content(content: str) -> int:
            test_client.refresh_index()
            return test_client.count_by_query(
                {"query": {"match": {CONTENT_FIELD_NAME: content}}}
            )

        chunks = make_chunks("original", 40)
        # The last request of the split batch has the chunk that exists.
        test_client.bulk_index_documents(chunks[-1:], tenant_state)
        request_sizes: list[int] = []
        send_bulk = test_client._client.bulk

        def record_bulk(body: str, **kwargs: Any) -> Any:
            request_sizes.append(len(body.encode()))
            return send_bulk(body=body, **kwargs)

        monkeypatch.setattr(test_client._client, "bulk", record_bulk)

        # Under test and postcondition.
        with pytest.raises(BulkIndexError):
            test_client.bulk_index_documents(chunks, tenant_state)
        assert count_by_content("original") == 40

        # Create-only adds the absent chunks and keeps the others.
        test_client.bulk_index_documents(
            make_chunks("ported", 60), tenant_state, use_create_only=True
        )
        assert count_by_content("original") == 40
        assert count_by_content("ported") == 20

        test_client.bulk_index_documents(
            make_chunks("rewritten", 60), tenant_state, update_if_exists=True
        )
        assert count_by_content("rewritten") == 60

        assert sum(request_sizes) > 4 * 10 * 1024 * 1024
        assert max(request_sizes) < 10 * 1024 * 1024

    def test_port_create_only_yields_to_forward_write(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The reindex port writes create-only, so a stale backlog write can
        NEVER overwrite a chunk the forward/live path already owns in FUTURE.

        The forward path indexes fresh content (internal versioning) and the
        ACL/metadata sync revokes access (internal partial update). A stale port
        snapshot that still grants access then tries to write the same chunk --
        create-only makes that a benign 409, so the fresh content and the revoked
        ACL both survive. (Previously the port used external versioning, whose
        epoch-ms version beat the internal one and re-applied the revoked ACL --
        the security bug this closes.)
        """
        _patch_global_tenant_state(monkeypatch, False)
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=tenant_state.multitenant
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        doc_id = "acl-clobber-doc"
        victim = "victim@example.com"
        chunk_id = get_opensearch_doc_chunk_id(
            tenant_state=tenant_state,
            document_id=doc_id,
            chunk_index=0,
            max_chunk_size=DEFAULT_MAX_CHUNK_SIZE,
        )
        granted = DocumentAccess.build(
            user_emails=[victim],
            user_groups=[],
            external_user_emails=[],
            external_user_group_ids=[],
            is_public=False,
        )

        # The stale PRESENT snapshot the port will later replay: stale content,
        # access still GRANTED to the victim.
        stale_snapshot = _create_test_document_chunk(
            document_id=doc_id,
            content="stale-snapshot",
            tenant_state=tenant_state,
            document_access=granted,
            last_updated=datetime(2025, 1, 1, tzinfo=timezone.utc),
        )

        # 1) Forward/live indexing writes fresh content (internal versioning).
        live = _create_test_document_chunk(
            document_id=doc_id,
            content="live-fresh",
            tenant_state=tenant_state,
            document_access=granted,
            last_updated=datetime.now(timezone.utc).replace(microsecond=0),
        )
        test_client.bulk_index_documents(
            documents=[live],
            tenant_state=tenant_state,
            update_if_exists=True,
        )

        # 2) Live ACL sync REVOKES the victim (internal partial update).
        test_client.bulk_update_documents(
            document_chunk_ids=[chunk_id],
            properties_to_update={ACCESS_CONTROL_LIST_FIELD_NAME: []},
        )
        revoked = test_client.get_document(chunk_id)
        assert revoked.content == "live-fresh"
        assert revoked.access_control_list == []  # access really gone
        version_before_port = test_client._client.get(
            index=test_client._index_name, id=chunk_id
        )["_version"]

        # 3) The stale port write lands AFTER, now CREATE-ONLY: the chunk already
        # exists (the forward path owns it), so this is a benign 409 -- no raise,
        # no overwrite. The port yields.
        test_client.bulk_index_documents(
            documents=[stale_snapshot],
            tenant_state=tenant_state,
            use_create_only=True,
        )

        after = test_client.get_document(chunk_id)
        assert after.content == "live-fresh"
        assert after.access_control_list == []
        assert prefix_user_email(victim) not in after.access_control_list

        # The port create was a no-op: stored _version is unchanged.
        version_after_port = test_client._client.get(
            index=test_client._index_name, id=chunk_id
        )["_version"]
        assert version_after_port == version_before_port

    def test_bulk_index_create_only_creates_absent_chunk(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """create-only writes a chunk that is absent (the common port case: the
        forward path has not touched this doc), and re-writing it is a benign
        no-op (idempotent re-port), not an error."""
        _patch_global_tenant_state(monkeypatch, False)
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=tenant_state.multitenant
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        doc_id = "create-only-doc"
        chunk_id = get_opensearch_doc_chunk_id(
            tenant_state=tenant_state,
            document_id=doc_id,
            chunk_index=0,
            max_chunk_size=DEFAULT_MAX_CHUNK_SIZE,
        )

        def port_write(content: str) -> None:
            chunk = _create_test_document_chunk(
                document_id=doc_id,
                chunk_index=0,
                content=content,
                tenant_state=tenant_state,
            )
            test_client.bulk_index_documents(
                documents=[chunk],
                tenant_state=tenant_state,
                use_create_only=True,
            )

        # Absent -> created.
        port_write("ported")
        assert test_client.get_document(chunk_id).content == "ported"

        # Re-port the same chunk -> benign 409, no raise, no change (idempotent).
        port_write("ported-again")
        assert test_client.get_document(chunk_id).content == "ported"

    def test_bulk_update_surface_document_missing(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A 404 document_missing on update is fatal by default, but surfaced as
        OpenSearchDocumentMissingError when the caller opts in (reindex port)."""
        _patch_global_tenant_state(monkeypatch, False)
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=tenant_state.multitenant
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        missing_id = get_opensearch_doc_chunk_id(
            tenant_state=tenant_state,
            document_id="does-not-exist",
            chunk_index=0,
            max_chunk_size=DEFAULT_MAX_CHUNK_SIZE,
        )

        # Default: a missing doc is fatal.
        with pytest.raises(OpenSearchUpdateError):
            test_client.bulk_update_documents(
                document_chunk_ids=[missing_id],
                properties_to_update={"hidden": True},
            )

        # Opted-in: surfaced as OpenSearchDocumentMissingError instead.
        with pytest.raises(OpenSearchDocumentMissingError) as exc:
            test_client.bulk_update_documents(
                document_chunk_ids=[missing_id],
                properties_to_update={"hidden": True},
                surface_document_missing=True,
            )
        assert missing_id in exc.value.missing_chunk_ids

    def test_get_document(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Tests getting a document."""
        # Precondition.
        _patch_global_tenant_state(monkeypatch, False)
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=tenant_state.multitenant
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        original_doc = _create_test_document_chunk(
            document_id="test-doc-get",
            chunk_index=0,
            content="Content to retrieve",
            tenant_state=tenant_state,
            # We only store second precision, so to make sure asserts work in
            # this test we'll deliberately lose some precision.
            last_updated=datetime.now(timezone.utc).replace(microsecond=0),
        )
        test_client.index_document(document=original_doc, tenant_state=tenant_state)

        # Under test.
        doc_chunk_id = get_opensearch_doc_chunk_id(
            tenant_state=tenant_state,
            document_id=original_doc.document_id,
            chunk_index=original_doc.chunk_index,
            max_chunk_size=original_doc.max_chunk_size,
        )
        retrieved_doc = test_client.get_document(document_chunk_id=doc_chunk_id)

        # Postcondition.
        assert retrieved_doc == original_doc

    def test_get_nonexistent_document(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Tests getting a nonexistent document raises an error."""
        # Precondition.
        _patch_global_tenant_state(monkeypatch, False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=False
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        # Under test and postcondition.
        with pytest.raises(Exception, match="404"):
            test_client.get_document(
                document_chunk_id="test_source__nonexistent__512__0"
            )

    def test_delete_existing_document(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Tests deleting an existing document returns True."""
        # Precondition.
        _patch_global_tenant_state(monkeypatch, False)
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=tenant_state.multitenant
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        doc = _create_test_document_chunk(
            document_id="test-doc-delete",
            chunk_index=0,
            content="Content to delete",
            tenant_state=tenant_state,
        )
        test_client.index_document(document=doc, tenant_state=tenant_state)

        # Under test.
        doc_chunk_id = get_opensearch_doc_chunk_id(
            tenant_state=tenant_state,
            document_id=doc.document_id,
            chunk_index=doc.chunk_index,
            max_chunk_size=doc.max_chunk_size,
        )
        result = test_client.delete_document(document_chunk_id=doc_chunk_id)

        # Postcondition.
        assert result is True
        # Verify the document is gone.
        with pytest.raises(NotFoundError, match="404"):
            test_client.get_document(document_chunk_id=doc_chunk_id)

    def test_delete_nonexistent_document(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Tests deleting a nonexistent document returns False."""
        # Precondition.
        _patch_global_tenant_state(monkeypatch, False)
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=tenant_state.multitenant
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        # Under test.
        result = test_client.delete_document(
            document_chunk_id="test_source__nonexistent__512__0"
        )

        # Postcondition.
        assert result is False

    def test_delete_by_query(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Tests deleting documents by query."""
        # Precondition.
        _patch_global_tenant_state(monkeypatch, False)
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=tenant_state.multitenant
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        # Index multiple documents.
        docs_to_delete = [
            _create_test_document_chunk(
                document_id="delete-me",
                chunk_index=i,
                content=f"Delete this {i}",
                tenant_state=tenant_state,
            )
            for i in range(3)
        ]
        docs_to_keep = [
            _create_test_document_chunk(
                document_id="keep-me",
                chunk_index=0,
                content="Keep this",
                tenant_state=tenant_state,
            )
        ]

        for doc in docs_to_delete + docs_to_keep:
            test_client.index_document(document=doc, tenant_state=tenant_state)
        test_client.refresh_index()

        query_body = DocumentQuery.delete_from_document_id_query(
            document_id="delete-me",
            tenant_state=tenant_state,
        )

        # Under test.
        num_deleted = test_client.delete_by_query(query_body=query_body)

        # Postcondition.
        assert num_deleted == 3

        # Verify deletion - the deleted documents should no longer exist.
        test_client.refresh_index()
        search_query = DocumentQuery.get_from_document_id_query(
            document_id="delete-me",
            tenant_state=tenant_state,
            index_filters=IndexFilters(access_control_list=None, tenant_id=None),
            include_hidden=False,
            max_chunk_size=DEFAULT_MAX_CHUNK_SIZE,
            min_chunk_index=None,
            max_chunk_index=None,
            get_full_document=False,
        )
        remaining_ids = test_client.search_for_document_ids(body=search_query)
        assert len(remaining_ids) == 0

        # Verify other documents still exist.
        keep_query = DocumentQuery.get_from_document_id_query(
            document_id="keep-me",
            tenant_state=tenant_state,
            index_filters=IndexFilters(access_control_list=None, tenant_id=None),
            include_hidden=False,
            max_chunk_size=DEFAULT_MAX_CHUNK_SIZE,
            min_chunk_index=None,
            max_chunk_index=None,
            get_full_document=False,
        )
        keep_ids = test_client.search_for_document_ids(body=keep_query)
        assert len(keep_ids) == 1

    def test_update_document(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Tests updating a document's properties."""
        # Precondition.
        _patch_global_tenant_state(monkeypatch, False)
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=tenant_state.multitenant
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        # Create a document to update.
        doc = _create_test_document_chunk(
            document_id="test-doc-update",
            chunk_index=0,
            content="Original content",
            tenant_state=tenant_state,
        )
        test_client.index_document(document=doc, tenant_state=tenant_state)

        # Under test.
        doc_chunk_id = get_opensearch_doc_chunk_id(
            tenant_state=tenant_state,
            document_id=doc.document_id,
            chunk_index=doc.chunk_index,
            max_chunk_size=doc.max_chunk_size,
        )
        properties_to_update = {
            "hidden": True,
            "global_boost": 5,
        }
        test_client.update_document(
            document_chunk_id=doc_chunk_id,
            properties_to_update=properties_to_update,
        )

        # Postcondition.
        # Retrieve the document and verify updates were applied.
        updated_doc = test_client.get_document(document_chunk_id=doc_chunk_id)
        assert updated_doc.hidden is True
        assert updated_doc.global_boost == 5
        # Other properties should remain unchanged.
        assert updated_doc.document_id == doc.document_id
        assert updated_doc.content == doc.content
        assert updated_doc.public == doc.public

    def test_update_nonexistent_document(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Tests updating a nonexistent document raises an error."""
        # Precondition.
        _patch_global_tenant_state(monkeypatch, False)
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=tenant_state.multitenant
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        # Under test and postcondition.
        # Try to update a document that doesn't exist.
        with pytest.raises(NotFoundError, match="404"):
            test_client.update_document(
                document_chunk_id="test_source__nonexistent__512__0",
                properties_to_update={"hidden": True},
            )

    def test_update_nonexistent_document_ignore_missing(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """
        Tests updating a nonexistent document with ignore_missing does not
        raise.
        """
        # Precondition.
        _patch_global_tenant_state(monkeypatch, False)
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=tenant_state.multitenant
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        # Under test and postcondition.
        # Updating a document that doesn't exist is a no-op when ignore_missing
        # is set.
        test_client.update_document(
            document_chunk_id="test_source__nonexistent__512__0",
            properties_to_update={"hidden": True},
            ignore_missing=True,
        )

    def test_bulk_update_documents(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Tests bulk updating document chunks' properties."""
        # Precondition.
        _patch_global_tenant_state(monkeypatch, False)
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=tenant_state.multitenant
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        # Create documents to update.
        docs = [
            _create_test_document_chunk(
                document_id="test-doc-bulk-update",
                chunk_index=i,
                content=f"Original content {i}",
                tenant_state=tenant_state,
            )
            for i in range(5)
        ]
        test_client.bulk_index_documents(documents=docs, tenant_state=tenant_state)

        # Under test.
        doc_chunk_ids = [
            get_opensearch_doc_chunk_id(
                tenant_state=tenant_state,
                document_id=doc.document_id,
                chunk_index=doc.chunk_index,
                max_chunk_size=doc.max_chunk_size,
            )
            for doc in docs
        ]
        properties_to_update = {
            "hidden": True,
            "global_boost": 7,
        }
        test_client.bulk_update_documents(
            document_chunk_ids=doc_chunk_ids,
            properties_to_update=properties_to_update,
        )

        # Postcondition.
        # Retrieve each document and verify updates were applied.
        for doc, doc_chunk_id in zip(docs, doc_chunk_ids, strict=True):
            updated_doc = test_client.get_document(document_chunk_id=doc_chunk_id)
            assert updated_doc.hidden is True
            assert updated_doc.global_boost == 7
            # Other properties should remain unchanged.
            assert updated_doc.document_id == doc.document_id
            assert updated_doc.content == doc.content
            assert updated_doc.public == doc.public

    def test_bulk_update_documents_empty_list(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Tests bulk updating with an empty list is a no-op."""
        # Precondition.
        _patch_global_tenant_state(monkeypatch, False)
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=tenant_state.multitenant
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        # Under test and postcondition.
        # Should not raise.
        test_client.bulk_update_documents(
            document_chunk_ids=[],
            properties_to_update={"hidden": True},
        )

    def test_bulk_update_nonexistent_documents(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """
        Tests bulk updating nonexistent document chunks raises
        OpenSearchUpdateError.

        OpenSearch returns a 404 ``document_missing_exception`` per missing
        chunk. Because the status is < 500, the implementation classifies these
        as fatal (non-retryable) and raises OpenSearchUpdateError.
        """
        # Precondition.
        _patch_global_tenant_state(monkeypatch, False)
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=tenant_state.multitenant
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        # Under test and postcondition.
        # Try to bulk update document chunks that do not exist.
        with pytest.raises(OpenSearchUpdateError, match="fatal error"):
            test_client.bulk_update_documents(
                document_chunk_ids=[
                    "test_source__nonexistent-1__512__0",
                    "test_source__nonexistent-2__512__0",
                ],
                properties_to_update={"hidden": True},
            )

    def test_bulk_update_nonexistent_documents_ignore_missing(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """
        Tests bulk updating with ignore_missing skips nonexistent chunks while
        still applying updates to the chunks that do exist.
        """
        # Precondition.
        _patch_global_tenant_state(monkeypatch, False)
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=tenant_state.multitenant
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        # Create a single document; the rest of the update targets won't exist.
        doc = _create_test_document_chunk(
            document_id="test-doc-bulk-update-ignore-missing",
            chunk_index=0,
            content="Original content",
            tenant_state=tenant_state,
        )
        test_client.index_document(document=doc, tenant_state=tenant_state)
        existing_id = get_opensearch_doc_chunk_id(
            tenant_state=tenant_state,
            document_id=doc.document_id,
            chunk_index=doc.chunk_index,
            max_chunk_size=doc.max_chunk_size,
        )

        # Under test.
        # Mix of one existing chunk and two nonexistent ones.
        test_client.bulk_update_documents(
            document_chunk_ids=[
                existing_id,
                "test_source__nonexistent-1__512__0",
                "test_source__nonexistent-2__512__0",
            ],
            properties_to_update={"hidden": True, "global_boost": 9},
            ignore_missing=True,
        )

        # Postcondition.
        # The existing chunk is updated; the missing ones are silently skipped.
        updated_doc = test_client.get_document(document_chunk_id=existing_id)
        assert updated_doc.hidden is True
        assert updated_doc.global_boost == 9

        # All-missing is also a no-op when ignore_missing is set.
        test_client.bulk_update_documents(
            document_chunk_ids=[
                "test_source__nonexistent-3__512__0",
                "test_source__nonexistent-4__512__0",
            ],
            properties_to_update={"hidden": True},
            ignore_missing=True,
        )

    def test_bulk_update_documents_retries_retryable_errors(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """
        Tests that retryable bulk-update errors (5xx + specific error types) are
        retried once, and the call succeeds overall if the retry succeeds.

        Guards the workaround for the OpenSearch 3.4.0 knn/derived_source bug.
        The transient errors are very hard to trigger from a test against a
        healthy OpenSearch, so we monkeypatch ``bulk`` to inject one.
        """
        # Precondition.
        _patch_global_tenant_state(monkeypatch, False)
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=tenant_state.multitenant
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        # Real chunk that the retry can successfully apply against.
        doc = _create_test_document_chunk(
            document_id="test-doc-retryable",
            chunk_index=0,
            content="content",
            tenant_state=tenant_state,
            hidden=False,
        )
        test_client.index_document(document=doc, tenant_state=tenant_state)
        doc_chunk_id = get_opensearch_doc_chunk_id(
            tenant_state=tenant_state,
            document_id=doc.document_id,
            chunk_index=doc.chunk_index,
            max_chunk_size=doc.max_chunk_size,
        )

        # Patch ``bulk`` so the first call returns a retryable failure for our
        # chunk, and the second call (the retry) performs the update for real
        # against OpenSearch.
        real_bulk = client_module.bulk
        call_count = 0

        def fake_bulk(
            client: Any, actions: Any, **kwargs: Any
        ) -> tuple[int, list[dict[str, Any]]]:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                # Simulate a retryable 5xx error for the single doc.
                return (
                    0,
                    [
                        {
                            "update": {
                                "_index": test_client._index_name,
                                "_id": doc_chunk_id,
                                "status": 503,
                                "error": {
                                    "type": "already_closed_exception",
                                    "reason": "Vector file closed bro.",
                                },
                            }
                        }
                    ],
                )
            # Subsequent call: actually run the update against OpenSearch.
            return real_bulk(client, actions, **kwargs)

        monkeypatch.setattr(client_module, "bulk", fake_bulk)

        # Under test.
        # Should not raise — fake_bulk reports a retryable failure first, then
        # the retry runs against the real OpenSearch and succeeds.
        test_client.bulk_update_documents(
            document_chunk_ids=[doc_chunk_id],
            properties_to_update={"hidden": True, "global_boost": 9},
        )

        # Postcondition.
        assert call_count == 2
        updated_doc = test_client.get_document(document_chunk_id=doc_chunk_id)
        assert updated_doc.hidden is True
        assert updated_doc.global_boost == 9
        # Other properties should remain unchanged.
        assert updated_doc.document_id == doc.document_id
        assert updated_doc.content == doc.content
        assert updated_doc.public == doc.public

    def test_bulk_update_documents_raises_on_success_count_mismatch(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """
        Tests that bulk_update_documents raises OpenSearchUpdateError when
        OpenSearch reports no errors but the number of successful operations
        does not match the number of requested chunk IDs.
        """
        # Precondition.
        _patch_global_tenant_state(monkeypatch, False)
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=tenant_state.multitenant
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        # Patch ``bulk`` to claim success but report fewer than requested.
        def fake_bulk(
            client: Any,  # noqa: ARG001
            actions: Any,  # noqa: ARG001
            **kwargs: Any,  # noqa: ARG001
        ) -> tuple[int, list[dict[str, Any]]]:
            return (1, [])

        monkeypatch.setattr(client_module, "bulk", fake_bulk)

        # Under test and postcondition.
        with pytest.raises(OpenSearchUpdateError, match="does not match"):
            test_client.bulk_update_documents(
                document_chunk_ids=[
                    "test_source__doc-1__512__0",
                    "test_source__doc-2__512__0",
                    "test_source__doc-3__512__0",
                ],
                properties_to_update={"hidden": True},
            )

    def test_hybrid_search_pipelines(
        self,
        test_client: OpenSearchIndexClient,
        search_pipeline: None,  # noqa: ARG002
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Tests hybrid search under every normalization pipeline."""
        # Precondition.
        _patch_global_tenant_state(monkeypatch, False)
        _patch_opensearch_match_highlights_disabled(monkeypatch, False)
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=tenant_state.multitenant
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)
        # Index documents.
        docs = {
            "doc-1": _create_test_document_chunk(
                document_id="doc-1",
                chunk_index=0,
                content="Python programming language tutorial",
                content_vector=_generate_test_vector(0.1),
                tenant_state=tenant_state,
            ),
            "doc-2": _create_test_document_chunk(
                document_id="doc-2",
                chunk_index=0,
                content="How to make cheese",
                content_vector=_generate_test_vector(0.2),
                tenant_state=tenant_state,
            ),
            "doc-3": _create_test_document_chunk(
                document_id="doc-3",
                chunk_index=0,
                content="C++ for newborns",
                content_vector=_generate_test_vector(0.15),
                tenant_state=tenant_state,
            ),
        }
        for doc in docs.values():
            test_client.index_document(document=doc, tenant_state=tenant_state)

        # Refresh index to make documents searchable.
        test_client.refresh_index()

        for pipeline in HybridSearchNormalizationPipeline:
            _patch_hybrid_search_normalization_pipeline(monkeypatch, pipeline)
            pipeline_name, pipeline_config = (
                get_normalization_pipeline_name_and_config()
            )
            test_client.create_search_pipeline(
                pipeline_id=pipeline_name,
                pipeline_body=pipeline_config,
            )

            # Search query.
            query_text = "Python programming"
            query_vector = _generate_test_vector(0.12)
            search_body = DocumentQuery.get_hybrid_search_query(
                query_text=query_text,
                query_vector=query_vector,
                num_hits=5,
                tenant_state=tenant_state,
                # We're not worried about filtering here. tenant_id in this object
                # is not relevant.
                index_filters=IndexFilters(access_control_list=None, tenant_id=None),
                include_hidden=False,
            )

            # Under test.
            results = test_client.search(
                body=search_body, search_pipeline_id=pipeline_name
            )

            # Postcondition.
            assert len(results) == len(docs)
            # Assert that all the chunks above are present.
            assert all(
                chunk.document_chunk.document_id in docs.keys() for chunk in results
            )
            # Make sure the chunk contents are preserved.
            for i, chunk in enumerate(results):
                expected = docs[chunk.document_chunk.document_id]
                assert chunk.document_chunk == DocumentChunkWithoutVectors(
                    **{
                        k: getattr(expected, k)  # ods: ignore[getattr]
                        for k in DocumentChunkWithoutVectors.model_fields
                    }
                )
                # Make sure score reporting seems reasonable (it should not be None
                # or 0).
                assert chunk.score
                # Make sure there is some kind of match highlight only for the first
                # result. The other results are so bad they're not expected to have
                # match highlights.
                if i == 0:
                    assert chunk.match_highlights.get(CONTENT_FIELD_NAME, [])

    def test_search_empty_index(
        self,
        test_client: OpenSearchIndexClient,
        search_pipeline: None,  # noqa: ARG002
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Tests search on an empty index returns an empty list."""
        # Precondition.
        _patch_global_tenant_state(monkeypatch, False)
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=tenant_state.multitenant
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)
        # Note no documents were indexed.

        # Search query.
        query_text = "test query"
        query_vector = _generate_test_vector(0.5)
        search_body = DocumentQuery.get_hybrid_search_query(
            query_text=query_text,
            query_vector=query_vector,
            num_hits=5,
            tenant_state=tenant_state,
            # We're not worried about filtering here. tenant_id in this object
            # is not relevant.
            index_filters=IndexFilters(access_control_list=None, tenant_id=None),
            include_hidden=False,
        )
        pipeline_name, _ = get_normalization_pipeline_name_and_config()

        # Under test.
        results = test_client.search(body=search_body, search_pipeline_id=pipeline_name)

        # Postcondition.
        assert len(results) == 0

    def test_hybrid_search_with_pipeline_and_filters(
        self,
        test_client: OpenSearchIndexClient,
        search_pipeline: None,  # noqa: ARG002
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """
        Tests search filters for ACL, hidden documents, and tenant isolation.
        """
        # Precondition.
        _patch_global_tenant_state(monkeypatch, True)
        _patch_opensearch_match_highlights_disabled(monkeypatch, False)
        tenant_x = TenantState(tenant_id="tenant-x", multitenant=True)
        tenant_y = TenantState(tenant_id="tenant-y", multitenant=True)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=tenant_x.multitenant
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        # Index documents with different public/hidden, ACL, and tenant states.
        docs = {
            "public-doc": _create_test_document_chunk(
                document_id="public-doc",
                chunk_index=0,
                content="Public document content",
                hidden=False,
                tenant_state=tenant_x,
            ),
            "hidden-doc": _create_test_document_chunk(
                document_id="hidden-doc",
                chunk_index=0,
                content="Hidden document content, spooky",
                hidden=True,
                tenant_state=tenant_x,
            ),
            "private-doc-user-a": _create_test_document_chunk(
                document_id="private-doc-user-a",
                chunk_index=0,
                content="Private document content, btw my SSN is 123-45-6789",
                hidden=False,
                tenant_state=tenant_x,
                document_access=DocumentAccess.build(
                    user_emails=["user-a@example.com", "user-b@example.com"],
                    user_groups=[],
                    external_user_emails=[],
                    external_user_group_ids=[],
                    is_public=False,
                ),
            ),
            "private-doc-user-b": _create_test_document_chunk(
                document_id="private-doc-user-b",
                chunk_index=0,
                content="Private document content, btw my SSN is 987-65-4321",
                hidden=False,
                tenant_state=tenant_x,
                document_access=DocumentAccess.build(
                    user_emails=["user-b@example.com"],
                    user_groups=[],
                    external_user_emails=[],
                    external_user_group_ids=[],
                    is_public=False,
                ),
            ),
            "should-not-exist-from-tenant-x-pov": _create_test_document_chunk(
                document_id="should-not-exist-from-tenant-x-pov",
                chunk_index=0,
                content="This is an entirely different tenant, x should never see this",
                # Make this as permissive as possible to exercise tenant
                # isolation.
                hidden=False,
                tenant_state=tenant_y,
            ),
        }
        for doc in docs.values():
            test_client.index_document(document=doc, tenant_state=doc.tenant_id)

        # Refresh index to make documents searchable.
        test_client.refresh_index()

        query_text = "document content"
        query_vector = _generate_test_vector(0.6)
        search_body = DocumentQuery.get_hybrid_search_query(
            query_text=query_text,
            query_vector=query_vector,
            num_hits=5,
            tenant_state=tenant_x,
            # The user should only be able to see their private docs. tenant_id
            # in this object is not relevant.
            index_filters=IndexFilters(
                access_control_list=[
                    prefix_user_email("user-a@example.com"),
                    prefix_user_email("user-c@example.com"),
                ],
                tenant_id=None,
            ),
            include_hidden=False,
        )
        pipeline_name, _ = get_normalization_pipeline_name_and_config()

        # Under test.
        results = test_client.search(body=search_body, search_pipeline_id=pipeline_name)

        # Postcondition.
        # Should only get the public, non-hidden document, and the private
        # document for which the user has access.
        assert len(results) == 2
        # NOTE: This test is not explicitly testing for how well results are
        # ordered; we're just assuming which doc will be the first result here.
        assert results[0].document_chunk.document_id == "public-doc"
        # Make sure the chunk contents are preserved.
        assert results[0].document_chunk == DocumentChunkWithoutVectors(
            **{
                k: getattr(docs["public-doc"], k)  # ods: ignore[getattr]
                for k in DocumentChunkWithoutVectors.model_fields
            }
        )
        # Make sure score reporting seems reasonable (it should not be None
        # or 0).
        assert results[0].score
        # Make sure there is some kind of match highlight.
        assert results[0].match_highlights.get(CONTENT_FIELD_NAME, [])
        # Same for the second result.
        assert results[1].document_chunk.document_id == "private-doc-user-a"
        assert results[1].document_chunk == DocumentChunkWithoutVectors(
            **{
                k: getattr(docs["private-doc-user-a"], k)  # ods: ignore[getattr]
                for k in DocumentChunkWithoutVectors.model_fields
            }
        )
        assert results[1].score
        assert results[1].match_highlights.get(CONTENT_FIELD_NAME, [])

    def test_project_id_filter_restricts_search_to_project_files(
        self,
        test_client: OpenSearchIndexClient,
        search_pipeline: None,  # noqa: ARG002
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """End-to-end proof that ``project_id_filter`` restricts search to the
        project's files.

        Three equally-relevant docs are indexed: a file in the target project, a
        file in a DIFFERENT project, and a connector doc with no project tag.
        Searching with ``project_id_filter`` for the target project must return
        ONLY the target project's file — proving the filter matches by project
        value (not merely "has any project tag"), and excludes both the other
        project and untagged connector content.
        """
        # Precondition.
        _patch_global_tenant_state(monkeypatch, False)
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=tenant_state.multitenant
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        project_id = 99
        other_project_id = 100
        # Three equally-relevant docs distinguished only by their project tag.
        project_file = _create_test_document_chunk(
            document_id="project-file",
            chunk_index=0,
            content="Quarterly planning notes",
            content_vector=_generate_test_vector(0.1),
            tenant_state=tenant_state,
            user_projects=[project_id],
        )
        other_project_file = _create_test_document_chunk(
            document_id="other-project-file",
            chunk_index=0,
            content="Quarterly planning notes",
            content_vector=_generate_test_vector(0.1),
            tenant_state=tenant_state,
            user_projects=[other_project_id],
        )
        connector_doc = _create_test_document_chunk(
            document_id="connector-doc",
            chunk_index=0,
            content="Quarterly planning notes",
            content_vector=_generate_test_vector(0.1),
            tenant_state=tenant_state,
            user_projects=None,
        )
        for doc in (project_file, other_project_file, connector_doc):
            test_client.index_document(document=doc, tenant_state=tenant_state)
        test_client.refresh_index()

        pipeline_name, _ = get_normalization_pipeline_name_and_config()
        query_text = "quarterly planning notes"
        query_vector = _generate_test_vector(0.1)

        def _search(index_filters: IndexFilters) -> set[str]:
            search_body = DocumentQuery.get_hybrid_search_query(
                query_text=query_text,
                query_vector=query_vector,
                num_hits=5,
                tenant_state=tenant_state,
                index_filters=index_filters,
                include_hidden=False,
            )
            return {
                chunk.document_chunk.document_id
                for chunk in test_client.search(
                    body=search_body, search_pipeline_id=pipeline_name
                )
            }

        # Control: no project filter → all three docs are searchable.
        unfiltered_ids = _search(IndexFilters(access_control_list=None, tenant_id=None))
        assert unfiltered_ids == {
            "project-file",
            "other-project-file",
            "connector-doc",
        }, "All docs should match the query when no project filter is applied"

        # Under test: project_id_filter alone restricts to the target project's
        # files — excluding both the OTHER project and the untagged connector doc.
        filtered_ids = _search(
            IndexFilters(
                access_control_list=None,
                tenant_id=None,
                project_id_filter=project_id,
            )
        )

        # Postcondition.
        assert filtered_ids == {"project-file"}, (
            "project_id_filter must restrict search to the target project's files "
            "only; the other project's file and the connector doc must be "
            f"excluded. Got: {filtered_ids}"
        )

    def test_project_id_filter_combined_with_document_sets_widens_search(
        self,
        test_client: OpenSearchIndexClient,
        search_pipeline: None,  # noqa: ARG002
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """End-to-end proof that ``project_id_filter`` is OR'd with another
        knowledge scope rather than intersected.

        With both ``project_id_filter`` and ``document_set`` set (the default
        persona + document-sets-in-a-project path), the search must return the
        project's files AND the document-set's docs, while still excluding
        untagged content.
        """
        # Precondition.
        _patch_global_tenant_state(monkeypatch, False)
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=tenant_state.multitenant
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        project_id = 99
        document_set = "engineering"
        project_file = _create_test_document_chunk(
            document_id="project-file",
            chunk_index=0,
            content="Quarterly planning notes",
            content_vector=_generate_test_vector(0.1),
            tenant_state=tenant_state,
            user_projects=[project_id],
        )
        doc_set_doc = _create_test_document_chunk(
            document_id="doc-set-doc",
            chunk_index=0,
            content="Quarterly planning notes",
            content_vector=_generate_test_vector(0.1),
            tenant_state=tenant_state,
            document_sets=[document_set],
        )
        untagged_doc = _create_test_document_chunk(
            document_id="untagged-doc",
            chunk_index=0,
            content="Quarterly planning notes",
            content_vector=_generate_test_vector(0.1),
            tenant_state=tenant_state,
        )
        for doc in (project_file, doc_set_doc, untagged_doc):
            test_client.index_document(document=doc, tenant_state=tenant_state)
        test_client.refresh_index()

        pipeline_name, _ = get_normalization_pipeline_name_and_config()
        search_body = DocumentQuery.get_hybrid_search_query(
            query_text="quarterly planning notes",
            query_vector=_generate_test_vector(0.1),
            num_hits=5,
            tenant_state=tenant_state,
            index_filters=IndexFilters(
                access_control_list=None,
                tenant_id=None,
                project_id_filter=project_id,
                document_set=[document_set],
            ),
            include_hidden=False,
        )
        result_ids = {
            chunk.document_chunk.document_id
            for chunk in test_client.search(
                body=search_body, search_pipeline_id=pipeline_name
            )
        }

        # Postcondition: project files OR document-set docs, but not untagged.
        assert result_ids == {"project-file", "doc-set-doc"}, (
            "project_id_filter combined with document_set must OR (widen) — "
            "returning both the project file and the document-set doc, while "
            f"excluding untagged content. Got: {result_ids}"
        )

    @pytest.mark.parametrize("vector_quantization", list(VectorQuantization))
    def test_hybrid_search_with_pipeline_and_filters_returns_chunks_with_related_content_first(
        self,
        test_client: OpenSearchIndexClient,
        search_pipeline: None,  # noqa: ARG002
        monkeypatch: pytest.MonkeyPatch,
        vector_quantization: VectorQuantization,
    ) -> None:
        """
        Tests search with a normalization pipeline and filters returns chunks
        with related content first.
        """
        # Precondition.
        _patch_global_tenant_state(monkeypatch, True)
        _patch_opensearch_match_highlights_disabled(monkeypatch, False)
        tenant_x = TenantState(tenant_id="tenant-x", multitenant=True)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128,
            multitenant=tenant_x.multitenant,
            vector_quantization=vector_quantization,
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        # Index documents with varying relevance to the query.
        # Vectors closer to query_vector (0.1) should rank higher.
        docs = [
            _create_test_document_chunk(
                document_id="highly-relevant",
                chunk_index=0,
                content="Artificial intelligence and machine learning transform technology",
                content_vector=_generate_test_vector(
                    0.1
                ),  # Very close to query vector.
                hidden=False,
                tenant_state=tenant_x,
            ),
            _create_test_document_chunk(
                document_id="somewhat-relevant",
                chunk_index=0,
                content="Computer programming with various languages",
                content_vector=_generate_test_vector(0.5),  # Far from query vector.
                hidden=False,
                tenant_state=tenant_x,
            ),
            _create_test_document_chunk(
                document_id="not-very-relevant",
                chunk_index=0,
                content="Cooking recipes for delicious meals",
                content_vector=_generate_test_vector(
                    0.9
                ),  # Very far from query vector.
                hidden=False,
                tenant_state=tenant_x,
            ),
            # These should be filtered out by public/hidden filters.
            _create_test_document_chunk(
                document_id="hidden-but-relevant",
                chunk_index=0,
                content="Artificial intelligence research papers",
                content_vector=_generate_test_vector(0.05),  # Very close but hidden.
                hidden=True,
                tenant_state=tenant_x,
            ),
            _create_test_document_chunk(
                document_id="private-but-relevant",
                chunk_index=0,
                content="Artificial intelligence industry analysis",
                content_vector=_generate_test_vector(0.08),  # Very close but private.
                document_access=DocumentAccess.build(
                    user_emails=[],
                    user_groups=[],
                    external_user_emails=[],
                    external_user_group_ids=[],
                    is_public=False,
                ),
                hidden=False,
                tenant_state=tenant_x,
            ),
        ]
        for doc in docs:
            test_client.index_document(document=doc, tenant_state=tenant_x)

        # Refresh index to make documents searchable.
        test_client.refresh_index()

        # Search query matching "highly-relevant" most closely.
        query_text = "artificial intelligence"
        query_vector = _generate_test_vector(0.1)
        search_body = DocumentQuery.get_hybrid_search_query(
            query_text=query_text,
            query_vector=query_vector,
            num_hits=5,
            tenant_state=tenant_x,
            # Explicitly pass in an empty list to enforce private doc filtering.
            index_filters=IndexFilters(access_control_list=[], tenant_id=None),
            include_hidden=False,
            vector_quantization=vector_quantization,
        )
        pipeline_name, _ = get_normalization_pipeline_name_and_config()

        # Under test.
        results = test_client.search(body=search_body, search_pipeline_id=pipeline_name)

        # Postcondition.
        # Should only get public, non-hidden documents (3 out of 5).
        assert len(results) == 3
        result_ids = [chunk.document_chunk.document_id for chunk in results]
        assert "highly-relevant" in result_ids
        assert "somewhat-relevant" in result_ids
        assert "not-very-relevant" in result_ids
        # Filtered out by public/hidden constraints.
        assert "hidden-but-relevant" not in result_ids
        assert "private-but-relevant" not in result_ids

        # Most relevant document should be first.
        assert results[0].document_chunk.document_id == "highly-relevant"

        # Make sure there is some kind of match highlight for the most relevant
        # result.
        match_highlights = results[0].match_highlights.get(CONTENT_FIELD_NAME, [])
        assert len(match_highlights) == 1
        # We expect the terms "Artificial" and "intelligence" to be matched.
        highlight_split = re.findall(r"<hi>(.*?)</hi>", match_highlights[0])
        assert len(highlight_split) == 2
        assert highlight_split[0] == "Artificial"
        assert highlight_split[1] == "intelligence"

        # Returned documents should be ordered by descending score.
        previous_score = float("inf")
        for result in results:
            current_score = result.score
            assert current_score
            assert current_score < previous_score
            previous_score = current_score

    @pytest.mark.parametrize("bulk", [False, True])
    def test_delete_by_query_multitenant_isolation(
        self,
        test_client: OpenSearchIndexClient,
        monkeypatch: pytest.MonkeyPatch,
        bulk: bool,
    ) -> None:
        """
        Tests delete_by_query respects tenant boundaries in multi-tenant mode.
        """
        # Precondition.
        _patch_global_tenant_state(monkeypatch, True)
        tenant_x = TenantState(tenant_id="tenant-x", multitenant=True)
        tenant_y = TenantState(tenant_id="tenant-y", multitenant=True)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=tenant_x.multitenant
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        # Although very unlikely in practice, let's use the same doc ID just to
        # make sure that doesn't break the index.
        tenant_x_chunks = [
            _create_test_document_chunk(
                document_id="doc",
                chunk_index=i,
                content=f"Tenant A Chunk {i}",
                tenant_state=tenant_x,
            )
            for i in range(3)
        ]

        tenant_y_chunks = [
            _create_test_document_chunk(
                document_id="doc",
                chunk_index=i,
                content=f"Tenant B Chunk {i}",
                tenant_state=tenant_y,
            )
            for i in range(2)
        ]

        for chunk in tenant_x_chunks + tenant_y_chunks:
            test_client.index_document(document=chunk, tenant_state=chunk.tenant_id)
        test_client.refresh_index()

        # Build deletion query for tenant-x only.
        query_body = (
            DocumentQuery.delete_from_document_ids_query(
                document_ids=["doc"], tenant_state=tenant_x
            )
            if bulk
            else DocumentQuery.delete_from_document_id_query(
                document_id="doc", tenant_state=tenant_x
            )
        )

        # Under test.
        # Delete tenant-x chunks using delete_by_query.
        num_deleted = test_client.delete_by_query(query_body=query_body)

        # Postcondition.
        assert num_deleted == 3

        # Verify tenant-x chunks are deleted.
        test_client.refresh_index()
        verify_query_x = DocumentQuery.get_from_document_id_query(
            document_id="doc",
            tenant_state=tenant_x,
            index_filters=IndexFilters(access_control_list=None, tenant_id=None),
            include_hidden=False,
            max_chunk_size=DEFAULT_MAX_CHUNK_SIZE,
            min_chunk_index=None,
            max_chunk_index=None,
            get_full_document=False,
        )
        remaining_a_ids = test_client.search_for_document_ids(body=verify_query_x)
        assert len(remaining_a_ids) == 0

        # Verify tenant-y chunks still exist.
        verify_query_y = DocumentQuery.get_from_document_id_query(
            document_id="doc",
            tenant_state=tenant_y,
            index_filters=IndexFilters(access_control_list=None, tenant_id=None),
            include_hidden=False,
            max_chunk_size=DEFAULT_MAX_CHUNK_SIZE,
            min_chunk_index=None,
            max_chunk_index=None,
            get_full_document=False,
        )
        remaining_y_ids = test_client.search_for_document_ids(body=verify_query_y)
        assert len(remaining_y_ids) == 2
        expected_y_ids = {
            get_opensearch_doc_chunk_id(
                tenant_state=tenant_y,
                document_id=chunk.document_id,
                chunk_index=chunk.chunk_index,
                max_chunk_size=chunk.max_chunk_size,
            )
            for chunk in tenant_y_chunks
        }
        assert set(remaining_y_ids) == expected_y_ids

    def test_set_cc_pair_ids_multitenant_isolation(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Tests that the cc_pair_ids update respects tenant boundaries."""
        # Precondition.
        _patch_global_tenant_state(monkeypatch, True)
        tenant_x = TenantState(tenant_id="tenant-x", multitenant=True)
        tenant_y = TenantState(tenant_id="tenant-y", multitenant=True)
        test_client.create_index(
            mappings=DocumentSchema.get_document_schema(
                vector_dimension=128, multitenant=True
            ),
            settings=DocumentSchema.get_index_settings_based_on_environment(),
        )
        chunks = {
            tenant.tenant_id: _create_test_document_chunk(
                document_id="doc", content="Shared doc ID", tenant_state=tenant
            )
            for tenant in (tenant_x, tenant_y)
        }
        for chunk in chunks.values():
            test_client.index_document(document=chunk, tenant_state=chunk.tenant_id)
        test_client.refresh_index()

        # Under test.
        num_updated = test_client.update_by_query(
            DocumentQuery.set_cc_pair_ids_query(
                doc_id_to_cc_pair_ids={"doc": [7]}, tenant_state=tenant_x
            )
        )

        # Postcondition.
        assert num_updated == 1
        cc_pair_ids = {
            tenant.tenant_id: test_client.get_document(
                get_opensearch_doc_chunk_id(
                    tenant_state=tenant,
                    document_id="doc",
                    chunk_index=0,
                    max_chunk_size=chunks[tenant.tenant_id].max_chunk_size,
                )
            ).cc_pair_ids
            for tenant in (tenant_x, tenant_y)
        }
        assert cc_pair_ids == {
            "tenant-x": [7],
            "tenant-y": chunks["tenant-y"].cc_pair_ids,
        }

    def test_delete_by_query_nonexistent_document(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """
        Tests delete_by_query for non-existent document returns 0 deleted.
        """
        # Precondition.
        _patch_global_tenant_state(monkeypatch, False)
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=tenant_state.multitenant
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        # Don't index any documents.

        # Build deletion query.
        query_body = DocumentQuery.delete_from_document_id_query(
            document_id="nonexistent-doc",
            tenant_state=tenant_state,
        )

        # Under test.
        num_deleted = test_client.delete_by_query(query_body=query_body)

        # Postcondition.
        assert num_deleted == 0

    def test_search_for_document_ids(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Tests search_for_document_ids method returns correct chunk IDs."""
        # Precondition.
        _patch_global_tenant_state(monkeypatch, False)
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=tenant_state.multitenant
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        # Index chunks for two different documents.
        doc1_chunks = [
            _create_test_document_chunk(
                document_id="doc-1",
                chunk_index=i,
                content=f"Doc 1 Chunk {i}",
                tenant_state=tenant_state,
            )
            for i in range(3)
        ]
        doc2_chunks = [
            _create_test_document_chunk(
                document_id="doc-2",
                chunk_index=i,
                content=f"Doc 2 Chunk {i}",
                tenant_state=tenant_state,
            )
            for i in range(2)
        ]

        for chunk in doc1_chunks + doc2_chunks:
            test_client.index_document(document=chunk, tenant_state=tenant_state)
        test_client.refresh_index()

        # Build query for doc-1.
        query_body = DocumentQuery.get_from_document_id_query(
            document_id="doc-1",
            tenant_state=tenant_state,
            index_filters=IndexFilters(access_control_list=None, tenant_id=None),
            include_hidden=False,
            max_chunk_size=DEFAULT_MAX_CHUNK_SIZE,
            min_chunk_index=None,
            max_chunk_index=None,
            get_full_document=False,
        )

        # Under test.
        chunk_ids = test_client.search_for_document_ids(body=query_body)

        # Postcondition.
        assert len(chunk_ids) == 3
        expected_ids = {
            get_opensearch_doc_chunk_id(
                tenant_state=tenant_state,
                document_id=chunk.document_id,
                chunk_index=chunk.chunk_index,
                max_chunk_size=chunk.max_chunk_size,
            )
            for chunk in doc1_chunks
        }
        assert set(chunk_ids) == expected_ids

    def test_search_with_no_document_access_can_retrieve_all_documents(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """
        Tests search with no document access can retrieve all documents, even
        private ones.
        """
        # Precondition.
        _patch_global_tenant_state(monkeypatch, False)
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=tenant_state.multitenant
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        # Index documents with different public/hidden and tenant states.
        docs = {
            "public-doc": _create_test_document_chunk(
                document_id="public-doc",
                chunk_index=0,
                content="Public document content",
                hidden=False,
                tenant_state=tenant_state,
            ),
            "hidden-doc": _create_test_document_chunk(
                document_id="hidden-doc",
                chunk_index=0,
                content="Hidden document content, spooky",
                hidden=True,
                tenant_state=tenant_state,
            ),
            "private-doc-user-a": _create_test_document_chunk(
                document_id="private-doc-user-a",
                chunk_index=0,
                content="Private document content, btw my SSN is 123-45-6789",
                hidden=False,
                tenant_state=tenant_state,
                document_access=DocumentAccess.build(
                    user_emails=["user-a@example.com"],
                    user_groups=[],
                    external_user_emails=[],
                    external_user_group_ids=[],
                    is_public=False,
                ),
            ),
        }
        for doc in docs.values():
            test_client.index_document(document=doc, tenant_state=tenant_state)

        # Refresh index to make documents searchable.
        test_client.refresh_index()

        # Build query for all documents.
        query_body = DocumentQuery.get_from_document_id_query(
            document_id="private-doc-user-a",
            tenant_state=tenant_state,
            # This is the input under test, notice None for acl.
            index_filters=IndexFilters(access_control_list=None, tenant_id=None),
            include_hidden=False,
            max_chunk_size=DEFAULT_MAX_CHUNK_SIZE,
            min_chunk_index=None,
            max_chunk_index=None,
            get_full_document=False,
        )

        # Under test.
        chunk_ids = test_client.search_for_document_ids(body=query_body)

        # Postcondition.
        # Even though this doc is private, because we supplied None for acl we
        # were able to retrieve it.
        assert len(chunk_ids) == 1
        # Since this is a chunk ID, it will have the doc ID in it plus other
        # stuff we don't care about in this test.
        assert chunk_ids[0].startswith("private-doc-user-a")

    def test_time_cutoff_filter(
        self,
        test_client: OpenSearchIndexClient,
        search_pipeline: None,  # noqa: ARG002
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Tests the time cutoff filter works."""
        # Precondition.
        _patch_global_tenant_state(monkeypatch, False)
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=tenant_state.multitenant
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        # Index docs with various ages.
        one_day_ago = datetime.now(timezone.utc) - timedelta(days=1)
        one_week_ago = datetime.now(timezone.utc) - timedelta(days=7)
        six_months_ago = datetime.now(timezone.utc) - timedelta(days=180)
        one_year_ago = datetime.now(timezone.utc) - timedelta(days=365)
        docs = [
            _create_test_document_chunk(
                document_id="one-day-ago",
                content="Good match",
                last_updated=one_day_ago,
                tenant_state=tenant_state,
            ),
            _create_test_document_chunk(
                document_id="one-year-ago",
                content="Good match",
                last_updated=one_year_ago,
                tenant_state=tenant_state,
            ),
            _create_test_document_chunk(
                document_id="no-last-updated",
                # Since we test for result ordering in the postconditions, let's
                # just make this content slightly less of a match with the query
                # so this test is not flaky from the ordering of the results.
                content="Still an ok match",
                last_updated=None,
                tenant_state=tenant_state,
            ),
        ]
        for doc in docs:
            test_client.index_document(document=doc, tenant_state=tenant_state)

        # Refresh index to make documents searchable.
        test_client.refresh_index()

        # Build query for documents updated in the last week.
        last_week_search_body = DocumentQuery.get_hybrid_search_query(
            query_text="Good match",
            query_vector=_generate_test_vector(0.1),
            num_hits=5,
            tenant_state=tenant_state,
            index_filters=IndexFilters(
                access_control_list=None,
                tenant_id=None,
                updated_at_range=TimeRange(start=one_week_ago),
            ),
            include_hidden=False,
        )
        last_six_months_search_body = DocumentQuery.get_hybrid_search_query(
            query_text="Good match",
            query_vector=_generate_test_vector(0.1),
            num_hits=5,
            tenant_state=tenant_state,
            index_filters=IndexFilters(
                access_control_list=None,
                tenant_id=None,
                updated_at_range=TimeRange(start=six_months_ago),
            ),
            include_hidden=False,
        )
        pipeline_name, _ = get_normalization_pipeline_name_and_config()

        # Under test.
        last_week_results = test_client.search(
            body=last_week_search_body,
            search_pipeline_id=pipeline_name,
        )
        last_six_months_results = test_client.search(
            body=last_six_months_search_body,
            search_pipeline_id=pipeline_name,
        )

        # Postcondition.
        # We expect to only get one-day-ago.
        assert len(last_week_results) == 1
        assert last_week_results[0].document_chunk.document_id == "one-day-ago"
        # We expect to get one-day-ago and no-last-updated since six months >
        # ASSUMED_DOCUMENT_AGE_DAYS.
        assert len(last_six_months_results) == 2
        assert last_six_months_results[0].document_chunk.document_id == "one-day-ago"
        assert (
            last_six_months_results[1].document_chunk.document_id == "no-last-updated"
        )

    def test_updated_in_past_window_uses_activity_overlap(
        self,
        test_client: OpenSearchIndexClient,
        search_pipeline: None,  # noqa: ARG002
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The "updated in window" overlap keeps a doc created before the window
        whose stored latest edit is after it (its in-window edit is unstored),
        while excluding docs created after the window or last edited before it."""
        # Precondition.
        _patch_global_tenant_state(monkeypatch, False)
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=tenant_state.multitenant
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        now = datetime.now(timezone.utc)
        docs = [
            # Created 8mo ago, stored latest edit 2mo ago (an in-window 5mo edit
            # is unstored). Must emerge.
            _create_test_document_chunk(
                document_id="edited-again-after-window",
                content="Good match",
                created_at=now - timedelta(days=8 * 30),
                last_updated=now - timedelta(days=2 * 30),
                tenant_state=tenant_state,
            ),
            # Created and last edited 2mo ago: it did not exist during the window,
            # so it cannot have been updated then. Must NOT emerge.
            _create_test_document_chunk(
                document_id="created-after-window",
                content="Good match",
                created_at=now - timedelta(days=2 * 30),
                last_updated=now - timedelta(days=2 * 30),
                tenant_state=tenant_state,
            ),
            # Last edited 9mo ago (before the window): its latest edit predates
            # the window start, so no update at/after 7mo. Must NOT emerge.
            _create_test_document_chunk(
                document_id="last-edited-before-window",
                content="Good match",
                created_at=now - timedelta(days=12 * 30),
                last_updated=now - timedelta(days=9 * 30),
                tenant_state=tenant_state,
            ),
        ]
        for doc in docs:
            test_client.index_document(document=doc, tenant_state=tenant_state)
        test_client.refresh_index()

        # "updated 4-7 months ago" as the overlap.
        search_body = DocumentQuery.get_hybrid_search_query(
            query_text="Good match",
            query_vector=_generate_test_vector(0.1),
            num_hits=5,
            tenant_state=tenant_state,
            index_filters=IndexFilters(
                access_control_list=None,
                tenant_id=None,
                updated_at_range=TimeRange(start=now - timedelta(days=7 * 30)),
                created_at_range=TimeRange(end=now - timedelta(days=4 * 30)),
            ),
            include_hidden=False,
        )
        pipeline_name, _ = get_normalization_pipeline_name_and_config()

        # Under test.
        results = test_client.search(
            body=search_body,
            search_pipeline_id=pipeline_name,
        )

        # Postcondition: only the doc whose activity span overlaps the window.
        result_ids = {result.document_chunk.document_id for result in results}
        assert result_ids == {"edited-again-after-window"}

    def test_random_search(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Tests the random search query works."""
        # Precondition.
        _patch_global_tenant_state(monkeypatch, False)
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=tenant_state.multitenant
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        # Index chunks for two different documents, one hidden one not.
        doc1_chunks = [
            _create_test_document_chunk(
                document_id="doc-1",
                chunk_index=i,
                content=f"Doc 1 Chunk {i}",
                tenant_state=tenant_state,
                hidden=False,
            )
            for i in range(3)
        ]
        doc2_chunks = [
            _create_test_document_chunk(
                document_id="doc-2",
                chunk_index=i,
                content=f"Doc 2 Chunk {i}",
                tenant_state=tenant_state,
                hidden=True,
            )
            for i in range(2)
        ]

        for chunk in doc1_chunks + doc2_chunks:
            test_client.index_document(document=chunk, tenant_state=tenant_state)
        test_client.refresh_index()

        # Build query.
        query_body = DocumentQuery.get_random_search_query(
            tenant_state=tenant_state,
            index_filters=IndexFilters(
                access_control_list=None, tenant_id=tenant_state.tenant_id
            ),
            num_to_retrieve=3,
        )

        # Under test.
        results = test_client.search(body=query_body, search_pipeline_id=None)

        # Postcondition.
        assert len(results) == 3
        assert {result.document_chunk.chunk_index for result in results} == {0, 1, 2}
        for result in results:
            # Note each result must be from doc 1, which is not hidden.
            expected_result = doc1_chunks[result.document_chunk.chunk_index]
            assert result.document_chunk == DocumentChunkWithoutVectors(
                **{
                    k: getattr(expected_result, k)  # ods: ignore[getattr]
                    for k in DocumentChunkWithoutVectors.model_fields
                }
            )

    def test_keyword_search(
        self,
        test_client: OpenSearchIndexClient,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """
        Tests keyword search with filters for ACL, hidden documents, and tenant
        isolation.
        """
        # Precondition.
        _patch_global_tenant_state(monkeypatch, True)
        _patch_opensearch_match_highlights_disabled(monkeypatch, False)
        tenant_x = TenantState(tenant_id="tenant-x", multitenant=True)
        tenant_y = TenantState(tenant_id="tenant-y", multitenant=True)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=tenant_x.multitenant
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        # Index documents with different public/hidden, ACL, and tenant states.
        docs = {
            "public-doc": _create_test_document_chunk(
                document_id="public-doc",
                chunk_index=0,
                content="Public document content",
                hidden=False,
                tenant_state=tenant_x,
            ),
            "hidden-doc": _create_test_document_chunk(
                document_id="hidden-doc",
                chunk_index=0,
                content="Hidden document content, spooky",
                hidden=True,
                tenant_state=tenant_x,
            ),
            "private-doc-user-a": _create_test_document_chunk(
                document_id="private-doc-user-a",
                chunk_index=0,
                content="Private document content, btw my SSN is 123-45-6789",
                hidden=False,
                tenant_state=tenant_x,
                document_access=DocumentAccess.build(
                    user_emails=["user-a@example.com", "user-b@example.com"],
                    user_groups=[],
                    external_user_emails=[],
                    external_user_group_ids=[],
                    is_public=False,
                ),
            ),
            # Tests that we don't return documents that don't match keywords at
            # all, even if they match filters.
            "private-but-not-relevant-doc-user-a": _create_test_document_chunk(
                document_id="private-but-not-relevant-doc-user-a",
                chunk_index=0,
                content="This text should not match the query at all",
                hidden=False,
                tenant_state=tenant_x,
                document_access=DocumentAccess.build(
                    user_emails=["user-a@example.com"],
                    user_groups=[],
                    external_user_emails=[],
                    external_user_group_ids=[],
                    is_public=False,
                ),
            ),
            "private-doc-user-b": _create_test_document_chunk(
                document_id="private-doc-user-b",
                chunk_index=0,
                content="Private document content, btw my SSN is 987-65-4321",
                hidden=False,
                tenant_state=tenant_x,
                document_access=DocumentAccess.build(
                    user_emails=["user-b@example.com"],
                    user_groups=[],
                    external_user_emails=[],
                    external_user_group_ids=[],
                    is_public=False,
                ),
            ),
            "should-not-exist-from-tenant-x-pov": _create_test_document_chunk(
                document_id="should-not-exist-from-tenant-x-pov",
                chunk_index=0,
                content="This is an entirely different tenant, x should never see this",
                # Make this as permissive as possible to exercise tenant
                # isolation.
                hidden=False,
                tenant_state=tenant_y,
            ),
        }
        for doc in docs.values():
            test_client.index_document(document=doc, tenant_state=doc.tenant_id)

        # Refresh index to make documents searchable.
        test_client.refresh_index()

        # Should not match private-but-not-relevant-doc-user-a.
        query_text = "document content"
        search_body = DocumentQuery.get_keyword_search_query(
            query_text=query_text,
            num_hits=5,
            tenant_state=tenant_x,
            # The user should only be able to see their private docs. tenant_id
            # in this object is not relevant.
            index_filters=IndexFilters(
                access_control_list=[
                    prefix_user_email("user-a@example.com"),
                    prefix_user_email("user-c@example.com"),
                ],
                tenant_id=None,
            ),
            include_hidden=False,
        )

        # Under test.
        results = test_client.search(body=search_body, search_pipeline_id=None)

        # Postcondition.
        # Should only get the public, non-hidden document, and the private
        # document for which the user has access.
        assert len(results) == 2
        # This should be the highest-ranked result, as a higher percentage of
        # the content matches the query.
        assert results[0].document_chunk.document_id == "public-doc"
        # Make sure the chunk contents are preserved.
        assert results[0].document_chunk == DocumentChunkWithoutVectors(
            **{
                k: getattr(docs["public-doc"], k)  # ods: ignore[getattr]
                for k in DocumentChunkWithoutVectors.model_fields
            }
        )
        # Make sure score reporting seems reasonable (it should not be None
        # or 0).
        assert results[0].score
        # Make sure there is some kind of match highlight.
        assert results[0].match_highlights.get(CONTENT_FIELD_NAME, [])
        # Same for the second result.
        assert results[1].document_chunk.document_id == "private-doc-user-a"
        assert results[1].document_chunk == DocumentChunkWithoutVectors(
            **{
                k: getattr(docs["private-doc-user-a"], k)  # ods: ignore[getattr]
                for k in DocumentChunkWithoutVectors.model_fields
            }
        )
        assert results[1].score
        assert results[1].match_highlights.get(CONTENT_FIELD_NAME, [])
        assert results[1].score < results[0].score

    @pytest.mark.parametrize("vector_quantization", list(VectorQuantization))
    def test_semantic_search(
        self,
        test_client: OpenSearchIndexClient,
        monkeypatch: pytest.MonkeyPatch,
        vector_quantization: VectorQuantization,
    ) -> None:
        """
        Tests semantic search with filters for ACL, hidden documents, and tenant
        isolation.

        The score assertions check that quantized fields are rescored with
        full-precision vectors, allowing floating-point rounding.
        """
        # Precondition.
        _patch_global_tenant_state(monkeypatch, True)
        tenant_x = TenantState(tenant_id="tenant-x", multitenant=True)
        tenant_y = TenantState(tenant_id="tenant-y", multitenant=True)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128,
            multitenant=tenant_x.multitenant,
            vector_quantization=vector_quantization,
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)

        # Index documents with different public/hidden, ACL, and tenant states.
        docs = {
            "public-doc": _create_test_document_chunk(
                document_id="public-doc",
                chunk_index=0,
                content="Public document content",
                hidden=False,
                tenant_state=tenant_x,
                # Make this identical to the query vector to test that this
                # result is returned first.
                content_vector=_generate_test_vector(0.6),
            ),
            "hidden-doc": _create_test_document_chunk(
                document_id="hidden-doc",
                chunk_index=0,
                content="Hidden document content, spooky",
                hidden=True,
                tenant_state=tenant_x,
            ),
            "private-doc-user-a": _create_test_document_chunk(
                document_id="private-doc-user-a",
                chunk_index=0,
                content="Private document content, btw my SSN is 123-45-6789",
                hidden=False,
                tenant_state=tenant_x,
                document_access=DocumentAccess.build(
                    user_emails=["user-a@example.com", "user-b@example.com"],
                    user_groups=[],
                    external_user_emails=[],
                    external_user_group_ids=[],
                    is_public=False,
                ),
                # Make this different from the query vector to test that this
                # result is returned second.
                content_vector=_generate_test_vector(0.5),
            ),
            "private-doc-user-b": _create_test_document_chunk(
                document_id="private-doc-user-b",
                chunk_index=0,
                content="Private document content, btw my SSN is 987-65-4321",
                hidden=False,
                tenant_state=tenant_x,
                document_access=DocumentAccess.build(
                    user_emails=["user-b@example.com"],
                    user_groups=[],
                    external_user_emails=[],
                    external_user_group_ids=[],
                    is_public=False,
                ),
            ),
            "should-not-exist-from-tenant-x-pov": _create_test_document_chunk(
                document_id="should-not-exist-from-tenant-x-pov",
                chunk_index=0,
                content="This is an entirely different tenant, x should never see this",
                # Make this as permissive as possible to exercise tenant
                # isolation.
                hidden=False,
                tenant_state=tenant_y,
            ),
        }
        for doc in docs.values():
            test_client.index_document(document=doc, tenant_state=doc.tenant_id)

        # Refresh index to make documents searchable.
        test_client.refresh_index()

        query_vector = _generate_test_vector(0.6)
        search_body = DocumentQuery.get_semantic_search_query(
            query_embedding=query_vector,
            num_hits=5,
            tenant_state=tenant_x,
            # The user should only be able to see their private docs. tenant_id
            # in this object is not relevant.
            index_filters=IndexFilters(
                access_control_list=[
                    prefix_user_email("user-a@example.com"),
                    prefix_user_email("user-c@example.com"),
                ],
                tenant_id=None,
            ),
            include_hidden=False,
            vector_quantization=vector_quantization,
        )

        # Under test.
        results = test_client.search(body=search_body, search_pipeline_id=None)

        # Postcondition.
        # Should only get the public, non-hidden document, and the private
        # document for which the user has access.
        assert len(results) == 2
        # We explicitly expect this to be the highest-ranked result.
        assert results[0].document_chunk.document_id == "public-doc"
        # Make sure the chunk contents are preserved.
        assert results[0].document_chunk == DocumentChunkWithoutVectors(
            **{
                k: getattr(docs["public-doc"], k)  # ods: ignore[getattr]
                for k in DocumentChunkWithoutVectors.model_fields
            }
        )
        assert results[0].score == pytest.approx(1.0, rel=0, abs=1e-6)
        # Same for the second result.
        assert results[1].document_chunk.document_id == "private-doc-user-a"
        assert results[1].document_chunk == DocumentChunkWithoutVectors(
            **{
                k: getattr(docs["private-doc-user-a"], k)  # ods: ignore[getattr]
                for k in DocumentChunkWithoutVectors.model_fields
            }
        )
        assert results[1].score
        assert 0.0 < results[1].score < 1.0


class TestSearchFailureMetrics:
    """Regression coverage for the OpenSearch search failure-rate metric.

    Before the fix, ``self._log_search_result_perf(..., raise_on_timeout=True)``
    ran after the metrics ``try/except`` block. When OpenSearch returned
    ``"timed_out": true`` in the response body, the helper raised
    ``RuntimeError`` outside the ``except`` arm, so the failure never reached
    ``record_opensearch_search_error`` and ``observe_opensearch_search`` had
    already been called with the timed-out duration.
    """

    @staticmethod
    def _timed_out_response() -> dict[str, Any]:
        """
        A minimally-valid mock OpenSearch search response with timed_out=true.
        """
        return {
            "took": 1234,
            "timed_out": True,
            "hits": {"hits": []},
        }

    @staticmethod
    def _make_client_with_canned_response(
        monkeypatch: pytest.MonkeyPatch, response: dict[str, Any]
    ) -> OpenSearchIndexClient:
        """
        Patches the OpenSearch class imported by ``client_module`` so that
        ``OpenSearchIndexClient.__init__`` constructs a mocked underlying client
        whose ``.search`` returns a mocked response. Lets us drive the timeout
        code path without hitting a real OpenSearch.
        """
        mock_underlying = MagicMock()
        mock_underlying.search.return_value = response
        monkeypatch.setattr(
            client_module, "OpenSearch", MagicMock(return_value=mock_underlying)
        )
        return OpenSearchIndexClient(index_name="test_index")

    def test_search_records_error_on_server_side_timeout(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Precondition.
        # Stub the metric boundary functions so we can assert the client routes
        # a timed-out response through the error path rather than the success
        # path.
        record_error_mock = MagicMock()
        observe_mock = MagicMock()
        monkeypatch.setattr(
            client_module, "record_opensearch_search_error", record_error_mock
        )
        monkeypatch.setattr(client_module, "observe_opensearch_search", observe_mock)

        client = self._make_client_with_canned_response(
            monkeypatch, self._timed_out_response()
        )

        # Under test.
        with pytest.raises(OpenSearchServerSideTimeout, match="timed out"):
            client.search(
                body={},
                search_pipeline_id=None,
                search_type=OpenSearchSearchType.HYBRID,
            )

        # Postcondition.
        # The timed-out search was recorded as an error and was NOT observed in
        # the latency histograms.
        assert record_error_mock.call_count == 1
        recorded_search_type, recorded_error_type = record_error_mock.call_args.args
        assert recorded_search_type == OpenSearchSearchType.HYBRID
        assert recorded_error_type == OpenSearchServerSideTimeout.__name__
        assert observe_mock.call_count == 0

    def test_search_for_document_ids_records_error_on_server_side_timeout(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Precondition.
        record_error_mock = MagicMock()
        observe_mock = MagicMock()
        monkeypatch.setattr(
            client_module, "record_opensearch_search_error", record_error_mock
        )
        monkeypatch.setattr(client_module, "observe_opensearch_search", observe_mock)

        client = self._make_client_with_canned_response(
            monkeypatch, self._timed_out_response()
        )

        # Under test.
        with pytest.raises(OpenSearchServerSideTimeout, match="timed out"):
            client.search_for_document_ids(
                body={"_source": False},
                search_type=OpenSearchSearchType.KEYWORD,
            )

        # Postcondition.
        assert record_error_mock.call_count == 1
        recorded_search_type, recorded_error_type = record_error_mock.call_args.args
        assert recorded_search_type == OpenSearchSearchType.KEYWORD
        assert recorded_error_type == OpenSearchServerSideTimeout.__name__
        assert observe_mock.call_count == 0

    @staticmethod
    def _index_pit_scan_chunks(
        client: OpenSearchIndexClient,
        tenant_state: TenantState,
        monkeypatch: pytest.MonkeyPatch,
    ) -> tuple[list[str], set[tuple[str, int]]]:
        """Index 3 docs x 5 regular chunks plus one large chunk (which the scan
        must exclude). Returns (doc_ids, expected regular (doc_id, chunk_index))."""
        _patch_global_tenant_state(monkeypatch, False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=False
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        client.create_index(mappings=mappings, settings=settings)

        doc_ids = ["doc-a", "doc-b", "doc-c"]
        regular = [
            _create_test_document_chunk(
                document_id=doc_id,
                chunk_index=ci,
                content=f"{doc_id}-{ci}",
                tenant_state=tenant_state,
            )
            for doc_id in doc_ids
            for ci in range(5)
        ]
        expected = {(doc_id, ci) for doc_id in doc_ids for ci in range(5)}
        # A large chunk (max_chunk_size != 512) shares doc-a/chunk 0 but gets a
        # distinct _id; the max_chunk_size filter must keep it out of the scan.
        large = _create_test_document_chunk(
            document_id="doc-a",
            chunk_index=0,
            content="large",
            tenant_state=tenant_state,
        ).model_copy(update={"max_chunk_size": 1024})
        client.bulk_index_documents(
            documents=regular + [large], tenant_state=tenant_state
        )
        client.refresh_index()
        return doc_ids, expected

    def test_pit_scan_full_coverage_and_order(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Paging the PIT scan covers every regular chunk exactly once, in
        (document_id, chunk_index) order, excluding the large chunk."""
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        doc_ids, expected = self._index_pit_scan_chunks(
            test_client, tenant_state, monkeypatch
        )

        pit_id = test_client.open_pit()
        seen: list[tuple[str, int]] = []
        search_after: list[object] | None = None
        while True:
            chunks, search_after, pit_id = test_client.fetch_chunks_for_doc_ids(
                pit_id,
                doc_ids,
                tenant_state=tenant_state,
                search_after=search_after,
                page_size=4,
            )
            seen.extend((c.document_id, c.chunk_index) for c in chunks)
            if search_after is None:
                break
        test_client.close_pit(pit_id)

        assert sorted(seen) == sorted(expected)  # every regular chunk, large excluded
        assert len(seen) == len(expected)  # exactly once, no dupes
        assert seen == sorted(seen)  # globally non-decreasing order

    def test_pit_scan_reopens_on_expiry(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A PIT deleted mid-scan is transparently re-opened; the scan resumes
        from the same cursor and still yields full coverage."""
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        doc_ids, expected = self._index_pit_scan_chunks(
            test_client, tenant_state, monkeypatch
        )

        stale_pit = test_client.open_pit()
        chunks, search_after, stale_pit = test_client.fetch_chunks_for_doc_ids(
            stale_pit, doc_ids, tenant_state=tenant_state, page_size=4
        )
        seen: list[tuple[str, int]] = [(c.document_id, c.chunk_index) for c in chunks]
        assert search_after is not None

        # Force expiry: delete the PIT out from under the scan.
        test_client.close_pit(stale_pit)

        pit_id = stale_pit
        while True:
            chunks, search_after, pit_id = test_client.fetch_chunks_for_doc_ids(
                pit_id,
                doc_ids,
                tenant_state=tenant_state,
                search_after=search_after,
                page_size=4,
            )
            seen.extend((c.document_id, c.chunk_index) for c in chunks)
            if search_after is None:
                break
        test_client.close_pit(pit_id)

        assert pit_id != stale_pit  # transparently re-opened
        assert sorted(seen) == sorted(expected)  # full coverage across the re-open

    def test_pit_scan_iterator_owns_lifecycle(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """iter_chunks_for_doc_ids yields full coverage and closes its PIT once."""
        tenant_state = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
        doc_ids, expected = self._index_pit_scan_chunks(
            test_client, tenant_state, monkeypatch
        )

        closed: list[str] = []
        original_close = test_client.close_pit

        def _spy_close(pit_id: str) -> None:
            closed.append(pit_id)
            original_close(pit_id)

        monkeypatch.setattr(test_client, "close_pit", _spy_close)

        seen = [
            (c.document_id, c.chunk_index)
            for page in test_client.iter_chunks_for_doc_ids(
                doc_ids, tenant_state=tenant_state, page_size=4
            )
            for c in page
        ]

        assert sorted(seen) == sorted(expected)
        assert seen == sorted(seen)
        assert len(closed) == 1  # PIT closed exactly once by the iterator

    def test_pit_scan_retries_reopen_once_then_raises(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A persistently-expiring PIT is retried once (re-open) then the error
        propagates — no infinite loop."""
        _patch_global_tenant_state(monkeypatch, False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=False
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)
        pit_id = test_client.open_pit()

        expired = NotFoundError(
            404,
            "search_phase_execution_exception",
            {"error": {"root_cause": [{"type": "search_context_missing_exception"}]}},
        )
        mock_search = MagicMock(side_effect=expired)
        monkeypatch.setattr(test_client._client, "search", mock_search)

        with pytest.raises(NotFoundError):
            test_client.fetch_chunks_for_doc_ids(
                pit_id,
                ["doc-a"],
                tenant_state=TenantState(
                    tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False
                ),
                page_size=4,
            )
        assert mock_search.call_count == 2  # original attempt + one reopened retry

    def test_pit_scan_raises_on_server_timeout(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A server-side timeout must raise, not be read as a short (final) page."""
        _patch_global_tenant_state(monkeypatch, False)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=False
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        test_client.create_index(mappings=mappings, settings=settings)
        pit_id = test_client.open_pit()

        monkeypatch.setattr(
            test_client._client,
            "search",
            MagicMock(return_value={"timed_out": True, "hits": {"hits": []}}),
        )

        with pytest.raises(OpenSearchServerSideTimeout):
            test_client.fetch_chunks_for_doc_ids(
                pit_id,
                ["doc-a"],
                tenant_state=TenantState(
                    tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False
                ),
                page_size=4,
            )


class TestIndexReclaimPrimitive:
    """count_by_query + reclaim_index_data (the old-index deletion primitive)."""

    def _create_mt_index(
        self, client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _patch_global_tenant_state(monkeypatch, True)
        mappings = DocumentSchema.get_document_schema(
            vector_dimension=128, multitenant=True
        )
        settings = DocumentSchema.get_index_settings_based_on_environment()
        client.create_index(mappings=mappings, settings=settings)

    def _index_docs(
        self,
        client: OpenSearchIndexClient,
        tenant_state: TenantState,
        prefix: str,
        count: int,
    ) -> None:
        for i in range(count):
            client.index_document(
                document=_create_test_document_chunk(
                    document_id=f"{prefix}-{i}",
                    content="content",
                    tenant_state=tenant_state,
                ),
                tenant_state=tenant_state,
            )

    @staticmethod
    def _tenant_term(tenant_id: str) -> dict[str, Any]:
        return {"query": {"term": {TENANT_ID_FIELD_NAME: {"value": tenant_id}}}}

    def test_count_by_query(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._create_mt_index(test_client, monkeypatch)
        ts = TenantState(tenant_id=f"tenant_{uuid.uuid4().hex}", multitenant=True)
        self._index_docs(test_client, ts, "doc", 3)
        test_client.refresh_index()

        assert test_client.count_by_query({"query": {"match_all": {}}}) == 3
        assert test_client.count_by_query(self._tenant_term(ts.tenant_id)) == 3

    def test_count_by_query_raises_on_shard_failure(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A partial count (shard failure) must raise, not under-report — it gates a
        destructive finalize, so it fails closed."""
        self._create_mt_index(test_client, monkeypatch)
        monkeypatch.setattr(
            test_client._client,
            "count",
            lambda *_, **__: {
                "count": 3,
                "_shards": {"total": 5, "successful": 4, "failed": 1},
            },
        )
        with pytest.raises(RuntimeError):
            test_client.count_by_query({"query": {"match_all": {}}})

    def test_reclaim_single_tenant_drops_whole_index(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._create_mt_index(test_client, monkeypatch)
        ts = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=True)
        self._index_docs(test_client, ts, "doc", 2)
        test_client.refresh_index()

        outcome = reclaim_index_data(
            test_client._index_name,
            TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False),
        )

        assert outcome == ReclaimOutcome.COMPLETE
        assert test_client.index_exists() is False

    def test_reclaim_multi_tenant_deletes_only_that_tenant(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._create_mt_index(test_client, monkeypatch)
        tenant_a = TenantState(tenant_id=f"tenant_{uuid.uuid4().hex}", multitenant=True)
        tenant_b = TenantState(tenant_id=f"tenant_{uuid.uuid4().hex}", multitenant=True)
        self._index_docs(test_client, tenant_a, "a", 3)
        self._index_docs(test_client, tenant_b, "b", 2)
        test_client.refresh_index()

        outcome = reclaim_index_data(test_client._index_name, tenant_a)
        test_client.refresh_index()

        assert outcome == ReclaimOutcome.COMPLETE
        assert test_client.count_by_query(self._tenant_term(tenant_a.tenant_id)) == 0
        # The shared index and the other tenant's slice are untouched.
        assert test_client.count_by_query(self._tenant_term(tenant_b.tenant_id)) == 2
        assert test_client.index_exists() is True

    def test_reclaim_incomplete_when_docs_remain(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """If a post-delete count still reports leftovers (a partial delete), the
        outcome is INCOMPLETE so the beat task retries next tick."""
        self._create_mt_index(test_client, monkeypatch)
        ts = TenantState(tenant_id=f"tenant_{uuid.uuid4().hex}", multitenant=True)
        self._index_docs(test_client, ts, "doc", 1)
        test_client.refresh_index()

        monkeypatch.setattr(OpenSearchIndexClient, "count_by_query", lambda *_: 3)
        outcome = reclaim_index_data(test_client._index_name, ts)
        assert outcome == ReclaimOutcome.INCOMPLETE

    def test_chunk_indices_are_found_in_the_cluster(
        self,
        opensearch_available: None,  # noqa: ARG002
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A chunk index is listed, and each tenant's chunks are counted apart.
        An index that does not exist counts as 0."""
        index_name = f"{CHUNK_INDEX_NAME_PREFIX}_test_{uuid.uuid4().hex[:8]}"
        tenant_a = TenantState(tenant_id=f"tenant_{uuid.uuid4().hex}", multitenant=True)
        tenant_b = TenantState(tenant_id=f"tenant_{uuid.uuid4().hex}", multitenant=True)
        with OpenSearchIndexClient(index_name=index_name) as client:
            try:
                self._create_mt_index(client, monkeypatch)
                self._index_docs(client, tenant_a, "a", 3)
                self._index_docs(client, tenant_b, "b", 2)
                client.refresh_index()

                index_names = list_chunk_index_names()
                assert index_name in index_names
                index_names.append(f"{index_name}_missing")
                assert count_tenant_chunks(index_names, tenant_a.tenant_id) == 3
                assert count_tenant_chunks(index_names, tenant_b.tenant_id) == 2
            finally:
                client.delete_index()

    def test_delete_tenant_chunks_stops_at_the_deadline(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Deletes one tenant's chunks and no other tenant's; past the deadline it
        deletes nothing and reports what is left."""
        self._create_mt_index(test_client, monkeypatch)
        tenant_a = TenantState(tenant_id=f"tenant_{uuid.uuid4().hex}", multitenant=True)
        tenant_b = TenantState(tenant_id=f"tenant_{uuid.uuid4().hex}", multitenant=True)
        self._index_docs(test_client, tenant_a, "a", 3)
        self._index_docs(test_client, tenant_b, "b", 2)
        test_client.refresh_index()
        index_names = [test_client._index_name, f"{test_client._index_name}_missing"]

        assert delete_tenant_chunks(index_names, tenant_a.tenant_id, deadline=0) == 3
        assert (
            delete_tenant_chunks(
                index_names, tenant_a.tenant_id, deadline=time.monotonic() + 60
            )
            == 0
        )
        assert count_tenant_chunks(index_names, tenant_a.tenant_id) == 0
        assert count_tenant_chunks(index_names, tenant_b.tenant_id) == 2

    def test_reclaim_missing_index_is_complete(
        self,
        opensearch_available: None,  # noqa: ARG002
    ) -> None:
        missing = f"test_missing_{uuid.uuid4().hex[:8]}"
        assert (
            reclaim_index_data(
                missing, TenantState(tenant_id="tenant_x", multitenant=True)
            )
            == ReclaimOutcome.COMPLETE
        )
        assert (
            reclaim_index_data(
                missing, TenantState(tenant_id="tenant_x", multitenant=False)
            )
            == ReclaimOutcome.COMPLETE
        )

    def test_delete_by_query_refresh_makes_deletes_visible(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """refresh=True makes the deletions immediately visible to a follow-up count;
        without it the count would read stale."""
        self._create_mt_index(test_client, monkeypatch)
        ts = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=True)
        self._index_docs(test_client, ts, "doc", 2)
        test_client.refresh_index()

        deleted = test_client.delete_by_query(
            {"query": {"match_all": {}}}, refresh=True
        )

        # No manual refresh before this count — refresh=True must have made it visible.
        assert deleted == 2
        assert test_client.count_by_query({"query": {"match_all": {}}}) == 0

    def test_delete_by_query_max_docs_bounds_deletion(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._create_mt_index(test_client, monkeypatch)
        ts = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=True)
        self._index_docs(test_client, ts, "doc", 5)
        test_client.refresh_index()

        deleted = test_client.delete_by_query(
            {"query": {"match_all": {}}}, refresh=True, max_docs=2
        )
        assert deleted == 2
        assert test_client.count_by_query({"query": {"match_all": {}}}) == 3

    def test_delete_by_query_deletes_a_chunk_updated_during_the_delete(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A chunk whose live version is newer than the refreshed one the delete
        searches is what a concurrent update leaves; the delete must still
        remove it."""
        self._create_mt_index(test_client, monkeypatch)
        test_client._client.indices.put_settings(
            index=test_client._index_name, body={"index": {"refresh_interval": "-1"}}
        )
        ts = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=True)
        self._index_docs(test_client, ts, "doc", 3)
        test_client.refresh_index()
        updated_chunk_id = get_opensearch_doc_chunk_id(
            tenant_state=ts, document_id="doc-0", chunk_index=0
        )
        test_client.update_document(updated_chunk_id, {"hidden": True})

        deleted = test_client.delete_by_query({"query": {"match_all": {}}})

        assert deleted == 3
        test_client.refresh_index()
        assert test_client.count_by_query({"query": {"match_all": {}}}) == 0

    def test_reclaim_multi_tenant_drains_over_multiple_calls(
        self, test_client: OpenSearchIndexClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A tenant larger than the per-call batch drains over repeated calls —
        INCOMPLETE until the last batch, then COMPLETE (the whale guard)."""
        self._create_mt_index(test_client, monkeypatch)
        monkeypatch.setattr(
            "onyx.document_index.opensearch.index_reclaim.OLD_INDEX_RECLAIM_DELETE_BATCH_SIZE",
            2,
        )
        ts = TenantState(tenant_id=f"tenant_{uuid.uuid4().hex}", multitenant=True)
        self._index_docs(test_client, ts, "doc", 5)
        test_client.refresh_index()

        name = test_client._index_name
        # 5 docs, batch 2: 3 left, then 1 left, then 0.
        assert reclaim_index_data(name, ts) == ReclaimOutcome.INCOMPLETE
        assert reclaim_index_data(name, ts) == ReclaimOutcome.INCOMPLETE
        assert reclaim_index_data(name, ts) == ReclaimOutcome.COMPLETE
        assert test_client.count_by_query(self._tenant_term(ts.tenant_id)) == 0
