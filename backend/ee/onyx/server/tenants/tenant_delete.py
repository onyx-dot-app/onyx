"""Count and delete a playground tenant's data in each store after its trial.

The control plane asks through `POST /tenants/data-delete` (control_plane_api.py),
which counts and queues the `delete_tenant_data` Celery task.
"""

import logging
import time

from ee.onyx.db.tenant_catalog import (
    count_tenant_catalog_rows,
    delete_tenant_catalog_rows__no_commit,
)
from ee.onyx.server.tenants.models import TenantDataCounts
from onyx.cache.factory import get_cache_backend
from onyx.configs.constants import ONYX_CLOUD_TENANT_ID, OnyxRedisLocks
from onyx.db.engine.sql_engine import get_catalog_session
from onyx.db.engine.tenant_utils import (
    drop_schema_on_every_shard,
    get_shards_holding_schema,
    validate_tenant_id,
)
from onyx.document_index.opensearch.tenant_chunks import (
    count_tenant_chunks,
    delete_tenant_chunks,
    list_chunk_index_names,
)
from onyx.file_store.file_store import get_default_file_store
from onyx.utils.logger import setup_logger
from shared_configs.configs import TENANT_ID_PREFIX, TENANT_TEMPLATE_SCHEMA

logger = setup_logger()

# The OpenSearch step and the S3 step each stop after this long; the next
# hourly run deletes the rest. The task holds a light worker thread while it runs.
TENANT_DELETE_TIME_BUDGET_S = 5 * 60
# One schema drop at a time across all tasks. A drop takes seconds and is cut
# off after its statement timeout (2 min per shard, see
# drop_schema_on_every_shard); a task waits up to _SCHEMA_DROP_WAIT_S for its
# turn, then leaves the drop to the next run.
_SCHEMA_DROP_LOCK_TTL_S = 10 * 60
_SCHEMA_DROP_WAIT_S = 60
# A queued task is not queued again while this marker lives. The task clears
# it when it ends; the TTL covers a worker that dies, and is shorter than the
# control plane's hourly call.
TENANT_DELETE_QUEUED_TTL_S = 58 * 60
# Schemas that are nobody's workspace: the rollout template (and its parity
# copies) that new tenants are cloned from, and the staff dev tenant.
_UNDELETABLE_TENANT_ID_PREFIXES = (TENANT_TEMPLATE_SCHEMA, f"{TENANT_ID_PREFIX}dev")


def is_deletable_tenant_id(tenant_id: str) -> bool:
    """Whether the id names a tenant workspace that the delete may remove."""
    return validate_tenant_id(tenant_id) and not tenant_id.startswith(
        _UNDELETABLE_TENANT_ID_PREFIXES
    )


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


def _queued_key(tenant_id: str) -> str:
    return f"tenant_delete:queued:{tenant_id}"


def try_mark_delete_queued(tenant_id: str) -> bool:
    """Mark the tenant's delete task as queued. False when it already is."""
    return get_cache_backend(tenant_id=ONYX_CLOUD_TENANT_ID).set_if_absent(
        _queued_key(tenant_id), 1, ex=TENANT_DELETE_QUEUED_TTL_S
    )


def clear_delete_queued(tenant_id: str) -> None:
    get_cache_backend(tenant_id=ONYX_CLOUD_TENANT_ID).delete(_queued_key(tenant_id))


def delete_tenant_data(tenant_id: str) -> TenantDataCounts:
    """Delete the tenant's chunks, objects, cache keys, schema and catalog rows,
    in that order, and return what is left. Every step can run again. The
    schema and catalog rows go only after every chunk is gone."""
    if not is_deletable_tenant_id(tenant_id):
        raise ValueError(f"Not a deletable tenant id: {tenant_id}")

    deadline = time.monotonic() + TENANT_DELETE_TIME_BUDGET_S
    # No database session is open during the OpenSearch and S3 calls.
    chunks_left = delete_tenant_chunks(list_chunk_index_names(), tenant_id, deadline)
    objects_deleted = get_default_file_store().delete_tenant_objects(
        tenant_id, deadline=time.monotonic() + TENANT_DELETE_TIME_BUDGET_S
    )
    get_cache_backend(tenant_id=tenant_id).delete_all_keys()

    shards_dropped: list[str] = []
    schema_step = "skipped, chunks left"
    if chunks_left == 0:
        drop_lock = get_cache_backend(tenant_id=ONYX_CLOUD_TENANT_ID).lock(
            OnyxRedisLocks.TENANT_SCHEMA_DROP_LOCK, timeout=_SCHEMA_DROP_LOCK_TTL_S
        )
        schema_step = "skipped, drop lock busy"
        if drop_lock.acquire(blocking=True, blocking_timeout=_SCHEMA_DROP_WAIT_S):
            try:
                shards_dropped = drop_schema_on_every_shard(tenant_id)
                with get_catalog_session() as db_session:
                    delete_tenant_catalog_rows__no_commit(db_session, tenant_id)
                    db_session.commit()
                schema_step = "done"
            finally:
                if drop_lock.owned():
                    drop_lock.release()

    counts = count_tenant_data(tenant_id)
    logger.log(
        logging.INFO if counts.nothing_left() else logging.WARNING,
        "Tenant data delete %s: objects deleted=%s, schema dropped from=%s, "
        "schema step %s; left chunks=%s objects=%s keys=%s shards=%s catalog_rows=%s",
        tenant_id,
        objects_deleted,
        shards_dropped,
        schema_step,
        counts.opensearch_chunks,
        counts.s3_objects,
        counts.redis_keys,
        counts.schema_shards,
        counts.catalog_rows,
    )
    return counts
