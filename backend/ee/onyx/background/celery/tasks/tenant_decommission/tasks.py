"""Deletes one idle, gated Cloud tenant when the control plane asks.

Runs on the monitoring worker, which Cloud runs at a fixed replica count and
which already runs tenant provisioning DDL.
"""

import time

from celery import shared_task

from ee.onyx.db.tenant_decommission import get_tenant_connector_counts
from ee.onyx.server.metrics.tenant_decommission_metrics import (
    inc_decommission_completed,
    inc_decommission_failed,
    inc_decommission_refused,
)
from ee.onyx.server.tenants.decommission import (
    DecommissionRefusalReason,
    check_decommission_eligibility,
    delete_tenant_data_plane_records,
    delete_tenant_from_control_plane,
    mark_all_cc_pairs_for_deletion,
    send_decommission_tenant_task,
)
from ee.onyx.server.tenants.product_gating import is_tenant_gated
from onyx.background.celery.apps.app_base import task_logger
from onyx.configs.constants import OnyxCeleryQueues, OnyxCeleryTask
from onyx.db.engine.tenant_utils import validate_tenant_id
from shared_configs.configs import MULTI_TENANT

# Celery applies rate_limit per worker. Cloud runs 3 monitoring replicas, so this
# gives at most 30 runs a minute. About 34 schema drops a minute was safe for the
# database writer.
DECOMMISSION_TENANT_RATE_LIMIT = "10/m"
# How long to wait between checks while connector deletion removes documents.
DECOMMISSION_POLL_INTERVAL_S = 10 * 60
# Stop waiting for connector deletion, or for the control plane, after this long.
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
    """Delete the tenant's schema, user mappings and control plane rows. Each
    step is safe to repeat, so a second run for the same tenant does no harm.
    Search index chunks are kept."""
    if not MULTI_TENANT:
        task_logger.warning("decommission_tenant: not multi-tenant, skipping")
        return

    started_at = first_attempt_at if first_attempt_at is not None else time.time()

    try:
        reason = check_decommission_eligibility(tenant_id)
        schema_already_dropped = (
            reason == DecommissionRefusalReason.UNKNOWN_TENANT
            and validate_tenant_id(tenant_id)
            and is_tenant_gated(tenant_id)
        )
        if reason is not None and not schema_already_dropped:
            task_logger.info(
                "decommission_tenant: refused tenant=%s reason=%s",
                tenant_id,
                reason.value,
            )
            inc_decommission_refused(stage="task", reason=reason.value)
            return

        if not schema_already_dropped:
            counts = get_tenant_connector_counts(tenant_id)
            if counts.cc_pairs > 0:
                _wait_for_connector_deletion(
                    tenant_id, started_at, counts.cc_pairs, counts.documents
                )
                return

            dropped_from = delete_tenant_data_plane_records(tenant_id)
            task_logger.info(
                "decommission_tenant: dropped tenant=%s shards=%s",
                tenant_id,
                dropped_from,
            )
        else:
            # An earlier run dropped the schema. Finish the steps after the drop.
            delete_tenant_data_plane_records(tenant_id)
    except Exception:
        task_logger.exception("decommission_tenant: failed tenant=%s", tenant_id)
        inc_decommission_failed(reason="data_plane_error")
        return

    try:
        delete_tenant_from_control_plane(tenant_id)
    except Exception:
        task_logger.exception(
            "decommission_tenant: control plane deletion failed tenant=%s", tenant_id
        )
        inc_decommission_failed(reason="control_plane_error")
        # The schema is gone, so the next run goes straight to this call.
        if time.time() - started_at < DECOMMISSION_MAX_AGE_S:
            send_decommission_tenant_task(
                tenant_id, started_at, DECOMMISSION_POLL_INTERVAL_S
            )
        return

    task_logger.info("decommission_tenant: completed tenant=%s", tenant_id)
    inc_decommission_completed()


def _wait_for_connector_deletion(
    tenant_id: str,
    started_at: float,
    cc_pair_count: int,
    document_count: int,
) -> None:
    """Mark the tenant's connectors for deletion and run this task again later.
    Connector deletion removes a cc_pair after it removes its documents."""
    if time.time() - started_at > DECOMMISSION_MAX_AGE_S:
        task_logger.error(
            "decommission_tenant: connector deletion did not finish in time "
            "tenant=%s cc_pairs=%d documents=%d",
            tenant_id,
            cc_pair_count,
            document_count,
        )
        inc_decommission_failed(reason="connector_deletion_timeout")
        return

    mark_all_cc_pairs_for_deletion(tenant_id)
    send_decommission_tenant_task(tenant_id, started_at, DECOMMISSION_POLL_INTERVAL_S)
    task_logger.info(
        "decommission_tenant: waiting for connector deletion tenant=%s "
        "cc_pairs=%d documents=%d",
        tenant_id,
        cc_pair_count,
        document_count,
    )
