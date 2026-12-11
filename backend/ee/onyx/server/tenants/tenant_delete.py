"""Count and delete a playground tenant's data in each store after its trial.

The control plane asks through `POST /tenants/data-delete` (control_plane_api.py),
which counts and queues the `delete_tenant_data` Celery task.
"""

import logging
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy.exc import ProgrammingError

from ee.onyx.configs.app_configs import GATED_TENANTS_KEY
from ee.onyx.db.tenant_catalog import (
    count_tenant_catalog_rows,
    delete_tenant_catalog_rows__no_commit,
)
from ee.onyx.server.tenants.deleting_tenants import (
    mark_tenant_deleting,
    unmark_tenant_deleting,
)
from ee.onyx.server.tenants.models import TenantDataCounts
from onyx.cache.factory import get_cache_backend, get_shared_cache_backend
from onyx.configs.constants import ONYX_CLOUD_TENANT_ID, OnyxRedisLocks
from onyx.db.engine.shard_routing import is_undefined_table
from onyx.db.engine.sql_engine import (
    get_catalog_session,
    get_session_for_schema_on_shard,
)
from onyx.db.engine.tenant_utils import (
    drop_schema_on_every_shard,
    get_shards_holding_schema,
    validate_tenant_id,
)
from onyx.db.index_attempt import has_running_index_attempt
from onyx.document_index.opensearch.tenant_chunks import (
    count_tenant_chunks,
    delete_tenant_chunks,
    list_chunk_index_names,
)
from onyx.file_store.file_store import get_default_file_store
from onyx.server.features.sandbox.fair_use import remove_tenant_from_non_paying
from onyx.utils.logger import setup_logger
from shared_configs.configs import (
    IS_PLAYGROUND,
    TENANT_ID_PREFIX,
    TENANT_TEMPLATE_SCHEMA,
)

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


# An index attempt updated within this window still has a live worker.
_RUNNING_ATTEMPT_WINDOW = timedelta(hours=1)


def is_deletable_tenant_id(tenant_id: str) -> bool:
    """Whether the id names a tenant workspace that the delete may remove."""
    return validate_tenant_id(tenant_id) and not tenant_id.startswith(
        _UNDELETABLE_TENANT_ID_PREFIXES
    )


def check_delete_allowed(tenant_id: str, schema_shards: list[str]) -> str | None:
    """Why the tenant's data must not be deleted now, or None. Only the
    playground deletes tenants; the tenant must be gated, and no index attempt
    in its schema may still be writing chunks."""
    if not IS_PLAYGROUND:
        return "not a playground deployment"
    # The primary, not a replica: this check guards a delete.
    cloud_cache = get_cache_backend(tenant_id=ONYX_CLOUD_TENANT_ID)
    if not cloud_cache.set_contains(GATED_TENANTS_KEY, tenant_id):
        return "tenant is not gated"
    updated_since = datetime.now(timezone.utc) - _RUNNING_ATTEMPT_WINDOW
    for shard_name in schema_shards:
        try:
            with get_session_for_schema_on_shard(
                shard_name=shard_name, schema_name=tenant_id
            ) as db_session:
                if has_running_index_attempt(db_session, updated_since):
                    return "an index attempt is still running"
        except ProgrammingError as error:
            # A schema without the table has no attempt to wait for.
            if not is_undefined_table(error):
                raise
    return None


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
    schema and catalog rows go only after every chunk is gone. Nothing is
    deleted when `check_delete_allowed` refuses."""
    if not is_deletable_tenant_id(tenant_id):
        raise ValueError(f"Not a deletable tenant id: {tenant_id}")
    refusal = check_delete_allowed(tenant_id, get_shards_holding_schema(tenant_id))
    if refusal is not None:
        # A tenant that was un-gated gets its scheduled work again.
        unmark_tenant_deleting(tenant_id)
        logger.warning("Tenant data delete %s: refused, %s", tenant_id, refusal)
        return count_tenant_data(tenant_id)
    # Set before any store is touched, so the beat fan-out sends no new task.
    mark_tenant_deleting(tenant_id)

    deadline = time.monotonic() + TENANT_DELETE_TIME_BUDGET_S
    # No database session is open during the OpenSearch and S3 calls.
    chunks_left = delete_tenant_chunks(list_chunk_index_names(), tenant_id, deadline)
    objects_deleted = get_default_file_store().delete_tenant_objects(
        tenant_id, deadline=time.monotonic() + TENANT_DELETE_TIME_BUDGET_S
    )
    get_cache_backend(tenant_id=tenant_id).delete_all_keys()
    # The node placement index needs no step: reconcile unindexes a placement
    # whose record, deleted with the tenant's cache keys, is gone.
    remove_tenant_from_non_paying(get_shared_cache_backend(), tenant_id)

    shards_dropped: list[str] = []
    schema_step = "skipped, chunks left"
    if chunks_left == 0:
        drop_lock = get_cache_backend(tenant_id=ONYX_CLOUD_TENANT_ID).lock(
            OnyxRedisLocks.TENANT_SCHEMA_DROP_LOCK, timeout=_SCHEMA_DROP_LOCK_TTL_S
        )
        schema_step = "skipped, drop lock busy"
        if drop_lock.acquire(blocking=True, blocking_timeout=_SCHEMA_DROP_WAIT_S):
            try:
                # Checked again: the trial can be extended during the run.
                late_refusal = check_delete_allowed(
                    tenant_id, get_shards_holding_schema(tenant_id)
                )
                if late_refusal is not None:
                    schema_step = f"refused, {late_refusal}"
                    unmark_tenant_deleting(tenant_id)
                else:
                    shards_dropped = drop_schema_on_every_shard(tenant_id)
                    with get_catalog_session() as db_session:
                        delete_tenant_catalog_rows__no_commit(db_session, tenant_id)
                        db_session.commit()
                    schema_step = "done"
            finally:
                if drop_lock.owned():
                    drop_lock.release()

    counts = count_tenant_data(tenant_id)
    if not counts.schema_shards:
        # No scheduled task can reach a tenant without a schema.
        unmark_tenant_deleting(tenant_id)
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
