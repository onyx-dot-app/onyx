"""What a playground tenant still has in each store after its trial.

The control plane asks through `POST /tenants/data-delete` (control_plane_api.py).
"""

from ee.onyx.db.tenant_catalog import count_tenant_catalog_rows
from ee.onyx.server.tenants.models import TenantDataCounts
from onyx.cache.factory import get_cache_backend
from onyx.db.engine.sql_engine import get_catalog_session
from onyx.db.engine.tenant_utils import get_shards_holding_schema
from onyx.document_index.opensearch.tenant_chunks import (
    count_tenant_chunks,
    list_chunk_index_names,
)
from onyx.file_store.file_store import get_default_file_store


def count_tenant_data(tenant_id: str) -> TenantDataCounts:
    """Count what the tenant has in OpenSearch, S3, Redis, its schema and the
    catalog tables. Pass an id that `validate_tenant_id` accepts."""
    # The external stores are read before any database session opens.
    opensearch_chunks = count_tenant_chunks(list_chunk_index_names(), tenant_id)
    s3_objects = get_default_file_store().count_tenant_objects(tenant_id)
    redis_keys = get_cache_backend(tenant_id=tenant_id).count_keys()
    schema_shards = get_shards_holding_schema(tenant_id)
    with get_catalog_session() as db_session:
        catalog_rows = count_tenant_catalog_rows(db_session, tenant_id)

    return TenantDataCounts(
        opensearch_chunks=opensearch_chunks,
        s3_objects=s3_objects,
        redis_keys=redis_keys,
        schema_shards=schema_shards,
        catalog_rows=catalog_rows,
    )
