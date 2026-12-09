"""Deletes one idle, gated Cloud tenant when the control plane asks.

Runs on the monitoring worker, which Cloud runs at a fixed replica count and
which already runs tenant provisioning DDL.
"""

import time

from celery import shared_task

from ee.onyx.db.tenant_decommission import drop_tenant_schema_on_all_shards
from ee.onyx.server.metrics.tenant_decommission_metrics import (
    inc_decommission_completed,
    inc_decommission_failed,
    inc_decommission_refused,
)
from ee.onyx.server.tenants.decommission import (
    DecommissionRefusalReason,
    check_decommission_eligibility,
    delete_tenant_catalog_records,
    delete_tenant_from_control_plane,
    delete_tenant_index_data,
    is_tenant_gated_on_primary,
    send_decommission_tenant_task,
)
from onyx.background.celery.apps.app_base import task_logger
from onyx.configs.constants import OnyxCeleryQueues, OnyxCeleryTask
from onyx.db.engine.tenant_utils import validate_tenant_id
from onyx.document_index.opensearch.index_reclaim import ReclaimOutcome
from shared_configs.configs import MULTI_TENANT

# Celery applies rate_limit per worker. Cloud runs 3 monitoring replicas, so this
# gives at most 30 runs a minute. About 34 schema drops a minute was safe for the
# database writer.
DECOMMISSION_TENANT_RATE_LIMIT = "10/m"
# Wait between attempts after a failed step.
DECOMMISSION_RETRY_INTERVAL_S = 10 * 60
# Stop retrying a tenant after this long.
DECOMMISSION_MAX_AGE_S = 3 * 24 * 60 * 60
# Search index deletion per run. On a large tenant, the next run continues.
DECOMMISSION_INDEX_TIME_BUDGET_S = 60
# Wait before the next run when search index chunks remain.
DECOMMISSION_INDEX_CONTINUE_INTERVAL_S = 30
# Runs that can end with chunks remaining. About 10M chunks at 10k a batch.
DECOMMISSION_MAX_INDEX_ATTEMPTS = 1000


@shared_task(
    name=OnyxCeleryTask.CLOUD_DECOMMISSION_TENANT,
    queue=OnyxCeleryQueues.MONITORING,
    ignore_result=True,
    rate_limit=DECOMMISSION_TENANT_RATE_LIMIT,
    trail=False,
)
def decommission_tenant(
    *,
    tenant_id: str,
    first_attempt_at: float | None = None,
    index_attempts: int = 0,
) -> None:
    """Delete the tenant's search index chunks, schema, catalog records and
    control plane rows.

    Each step is safe to repeat. A failed step schedules another run, which
    continues from the first step that is not done. The schema is dropped only
    after no chunks of the tenant remain, because the schema names the indexes.
    """
    if not MULTI_TENANT:
        task_logger.warning("decommission_tenant: not multi-tenant, skipping")
        return

    started_at = first_attempt_at if first_attempt_at is not None else time.time()
    step = "search_index"
    try:
        reason = check_decommission_eligibility(tenant_id)
        schema_already_dropped = (
            reason == DecommissionRefusalReason.UNKNOWN_TENANT
            and validate_tenant_id(tenant_id)
            and is_tenant_gated_on_primary(tenant_id)
        )
        if reason is not None and not schema_already_dropped:
            _refuse(tenant_id, reason)
            return

        # After the schema drop the index names are gone, and so are the chunks.
        if not schema_already_dropped:
            if not _still_gated(tenant_id):
                return
            outcome = delete_tenant_index_data(
                tenant_id, DECOMMISSION_INDEX_TIME_BUDGET_S
            )
            if outcome != ReclaimOutcome.COMPLETE:
                _continue_index_deletion(tenant_id, started_at, index_attempts)
                return

        step = "data_plane"
        # Runs on the resume path too: the drop checks every shard, so it also
        # removes a copy the catalog placement does not point to.
        if not _still_gated(tenant_id):
            return
        dropped_from = drop_tenant_schema_on_all_shards(tenant_id)
        task_logger.info(
            "decommission_tenant: dropped tenant=%s shards=%s resumed=%s",
            tenant_id,
            dropped_from,
            schema_already_dropped,
        )

        if not _still_gated(tenant_id):
            return
        delete_tenant_catalog_records(tenant_id)

        if not _still_gated(tenant_id):
            return
        step = "control_plane"
        delete_tenant_from_control_plane(tenant_id)
    except Exception:
        task_logger.exception(
            "decommission_tenant: %s step failed tenant=%s", step, tenant_id
        )
        inc_decommission_failed(reason=f"{step}_error")
        _retry(tenant_id, started_at, index_attempts)
        return

    task_logger.info("decommission_tenant: completed tenant=%s", tenant_id)
    inc_decommission_completed()


def _refuse(tenant_id: str, reason: DecommissionRefusalReason) -> None:
    task_logger.info(
        "decommission_tenant: refused tenant=%s reason=%s", tenant_id, reason.value
    )
    inc_decommission_refused(stage="task", reason=reason.value)


def _still_gated(tenant_id: str) -> bool:
    """Check gating again just before a destructive step, to narrow the race
    with a tenant that is reactivated while the task runs."""
    if is_tenant_gated_on_primary(tenant_id):
        return True
    task_logger.warning(
        "decommission_tenant: tenant=%s was ungated during decommission", tenant_id
    )
    _refuse(tenant_id, DecommissionRefusalReason.NOT_GATED)
    return False


def _retry(tenant_id: str, started_at: float, index_attempts: int) -> None:
    if time.time() - started_at >= DECOMMISSION_MAX_AGE_S:
        task_logger.error(
            "decommission_tenant: giving up after retries tenant=%s", tenant_id
        )
        return
    send_decommission_tenant_task(
        tenant_id, started_at, DECOMMISSION_RETRY_INTERVAL_S, index_attempts
    )


def _continue_index_deletion(
    tenant_id: str, started_at: float, index_attempts: int
) -> None:
    """Run again soon to delete more chunks. The schema stays until no chunks
    remain, so a stop here keeps the tenant whole."""
    next_attempt = index_attempts + 1
    if (
        next_attempt >= DECOMMISSION_MAX_INDEX_ATTEMPTS
        or time.time() - started_at >= DECOMMISSION_MAX_AGE_S
    ):
        task_logger.error(
            "decommission_tenant: giving up with search index chunks remaining "
            "tenant=%s attempts=%s",
            tenant_id,
            next_attempt,
        )
        inc_decommission_failed(reason="search_index_incomplete")
        return
    task_logger.info(
        "decommission_tenant: search index chunks remain tenant=%s attempt=%s",
        tenant_id,
        next_attempt,
    )
    send_decommission_tenant_task(
        tenant_id, started_at, DECOMMISSION_INDEX_CONTINUE_INTERVAL_S, next_attempt
    )
