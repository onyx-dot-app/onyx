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
    is_tenant_gated_on_primary,
    send_decommission_tenant_task,
)
from onyx.background.celery.apps.app_base import task_logger
from onyx.configs.constants import OnyxCeleryQueues, OnyxCeleryTask
from onyx.db.engine.tenant_utils import validate_tenant_id
from shared_configs.configs import MULTI_TENANT

# Celery applies rate_limit per worker. Cloud runs 3 monitoring replicas, so this
# gives at most 30 runs a minute. About 34 schema drops a minute was safe for the
# database writer.
DECOMMISSION_TENANT_RATE_LIMIT = "10/m"
# Wait between attempts after a failed step.
DECOMMISSION_RETRY_INTERVAL_S = 10 * 60
# Stop retrying a tenant after this long.
DECOMMISSION_MAX_AGE_S = 3 * 24 * 60 * 60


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
) -> None:
    """Delete the tenant's schema, catalog records and control plane rows.

    Each step is safe to repeat. A failed step schedules another run, which
    continues from the first step that is not done. Search index chunks are kept.
    """
    if not MULTI_TENANT:
        task_logger.warning("decommission_tenant: not multi-tenant, skipping")
        return

    started_at = first_attempt_at if first_attempt_at is not None else time.time()
    step = "data_plane"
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
        _retry(tenant_id, started_at)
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


def _retry(tenant_id: str, started_at: float) -> None:
    if time.time() - started_at >= DECOMMISSION_MAX_AGE_S:
        task_logger.error(
            "decommission_tenant: giving up after retries tenant=%s", tenant_id
        )
        return
    send_decommission_tenant_task(tenant_id, started_at, DECOMMISSION_RETRY_INTERVAL_S)
