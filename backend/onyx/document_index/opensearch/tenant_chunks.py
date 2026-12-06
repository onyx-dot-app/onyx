"""One tenant's chunks across every chunk index in a multi-tenant cluster.

Tenants share the chunk indices and are told apart by the `tenant_id` field. A
tenant can have chunks in several indices at once (the current one, a reindex
target, an old index not yet reclaimed). These helpers list the indices from the
cluster.
"""

from typing import Any

from opensearchpy import NotFoundError

from onyx.configs.app_configs import DISABLE_VECTOR_DB
from onyx.document_index.opensearch.client import (
    OpenSearchClient,
    OpenSearchIndexClient,
)
from onyx.document_index.opensearch.schema import TENANT_ID_FIELD_NAME

# Every chunk index name starts with this: `danswer_chunk_<model>`, optionally
# with the alternate-index suffix.
CHUNK_INDEX_NAME_PREFIX = "danswer_chunk"


def tenant_chunk_query(tenant_id: str) -> dict[str, Any]:
    return {"query": {"term": {TENANT_ID_FIELD_NAME: {"value": tenant_id}}}}


def list_chunk_index_names() -> list[str]:
    """Names of the chunk indices in the cluster. Empty without a vector DB."""
    if DISABLE_VECTOR_DB:
        return []
    with OpenSearchClient() as client:
        return client.list_index_names(f"{CHUNK_INDEX_NAME_PREFIX}*")


def count_tenant_chunks(index_names: list[str], tenant_id: str) -> int:
    """Chunks of one tenant summed over the given indices. An index that does
    not exist counts as 0."""
    query = tenant_chunk_query(tenant_id)
    total = 0
    for index_name in index_names:
        with OpenSearchIndexClient(index_name=index_name) as client:
            try:
                total += client.count_by_query(query)
            except NotFoundError:
                continue
    return total
