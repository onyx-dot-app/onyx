"""External dependency tests for the pre-swap warm-up run against a real index."""

import random
import uuid
from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from onyx.cache.factory import get_cache_backend
from onyx.db.enums import VectorQuantization
from onyx.document_index.interfaces import TenantState
from onyx.document_index.opensearch import pre_swap_warmup
from onyx.document_index.opensearch.client import (
    OpenSearchIndexClient,
    wait_for_opensearch_with_timeout,
)
from onyx.document_index.opensearch.opensearch_document_index import (
    OpenSearchDocumentIndex,
)
from onyx.document_index.opensearch.pre_swap_warmup import (
    mark_pre_swap_warmup_done,
    pre_swap_warmup_key,
    warm_index_before_swap,
)
from onyx.indexing.models import ChunkEmbedding
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.document_index.conftest import (
    EMBEDDING_DIM,
    make_chunk,
    make_indexing_metadata,
)

_NUM_DOCS = 20
# Never a real search settings id, so the test owns the cache key.
_SEARCH_SETTINGS_ID = 900_000_000 + random.randint(0, 99_999)


@pytest.fixture(scope="module")
def warmup_index_name() -> Iterator[str]:
    """A 7-bit index with a few chunks."""
    if not wait_for_opensearch_with_timeout():
        pytest.fail("OpenSearch is not available.")
    index_name = f"test_pre_swap_warmup_{uuid.uuid4().hex[:8]}"
    document_index = OpenSearchDocumentIndex(
        tenant_state=TenantState(
            tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE, multitenant=False
        ),
        index_name=index_name,
        embedding_dim=EMBEDDING_DIM,
        vector_quantization=VectorQuantization.SCALAR_7_BIT,
    )
    with OpenSearchIndexClient(index_name=index_name) as client:
        try:
            document_index.verify_and_create_index_if_necessary(
                embedding_dim=EMBEDDING_DIM
            )
            rng = random.Random(7)
            doc_ids = [f"warmup_doc_{i}" for i in range(_NUM_DOCS)]
            document_index.index(
                chunks=[
                    make_chunk(doc_id, content=f"document {doc_id}").model_copy(
                        update={
                            "embeddings": ChunkEmbedding(
                                full_embedding=[
                                    rng.gauss(0.0, 1.0) for _ in range(EMBEDDING_DIM)
                                ],
                                mini_chunk_embeddings=[],
                            )
                        }
                    )
                    for doc_id in doc_ids
                ],
                indexing_metadata=make_indexing_metadata(
                    doc_ids, old_counts=[0] * _NUM_DOCS, new_counts=[1] * _NUM_DOCS
                ),
            )
            client.refresh_index()
            yield index_name
        finally:
            client.delete_index()


def _run_warmup(index_name: str, target_ms: int) -> tuple[int, list[Any]]:
    """Runs the warm-up with a cap of 30 queries and returns the query count and
    the hits of each query."""
    results: list[Any] = []
    real_search = OpenSearchIndexClient.search_for_chunk_keys

    def spy(self: OpenSearchIndexClient, *args: Any, **kwargs: Any) -> Any:
        hits = real_search(self, *args, **kwargs)
        results.append(hits)
        return hits

    get_cache_backend().delete(pre_swap_warmup_key(_SEARCH_SETTINGS_ID))
    with (
        patch.object(pre_swap_warmup, "PRE_SWAP_WARMUP_MAX_QUERIES", 30),
        patch.object(pre_swap_warmup, "PRE_SWAP_WARMUP_TARGET_MS", target_ms),
        patch.object(OpenSearchIndexClient, "search_for_chunk_keys", spy),
    ):
        warm_index_before_swap(
            _SEARCH_SETTINGS_ID,
            index_name,
            EMBEDDING_DIM,
            VectorQuantization.SCALAR_7_BIT,
        )
    return len(results), results


def _warmup_marked_done() -> bool:
    return get_cache_backend().get(pre_swap_warmup_key(_SEARCH_SETTINGS_ID)) == b"done"


def test_warmup_stops_at_the_query_cap(
    warmup_index_name: str,
    tenant_context: None,  # noqa: ARG001
) -> None:
    """A target no batch can reach runs until the query cap, and every query
    returns the chunk keys of real hits."""
    try:
        query_count, results = _run_warmup(warmup_index_name, target_ms=0)
        assert query_count == 30
        assert all(len(hits) > 0 for hits in results)
        assert _warmup_marked_done()
    finally:
        get_cache_backend().delete(pre_swap_warmup_key(_SEARCH_SETTINGS_ID))


def test_warmup_stops_after_a_batch_under_the_target(
    warmup_index_name: str,
    tenant_context: None,  # noqa: ARG001
) -> None:
    try:
        query_count, _ = _run_warmup(warmup_index_name, target_ms=60_000)
        assert query_count == pre_swap_warmup._BATCH_SIZE
        assert _warmup_marked_done()
    finally:
        get_cache_backend().delete(pre_swap_warmup_key(_SEARCH_SETTINGS_ID))


def test_a_failed_done_write_is_retried() -> None:
    """A transient cache error must not leave the gate held until the in-flight key
    expires."""
    cache = MagicMock()
    cache.set.side_effect = [RuntimeError("cache unavailable"), None]
    with patch.object(pre_swap_warmup, "get_cache_backend", return_value=cache):
        mark_pre_swap_warmup_done(_SEARCH_SETTINGS_ID)
    assert cache.set.call_count == 2
