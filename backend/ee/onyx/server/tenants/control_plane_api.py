"""Routes the control plane calls on the data plane: product gating, tier
updates, tenant decommission, playground usage limits, the playground tenant
delete, and the emails the control plane asks for (POST /control-plane/emails;
the control plane treats a 2xx as done, a 4xx as done with an error and a 5xx as
"ask again later"). Mounted on every multi-tenant deployment, the playground
included. The billing routes in billing_api.py are not."""

from typing import Literal

from fastapi import APIRouter, Depends, Response

from ee.onyx.email.control_plane.models import (
    ControlPlaneEmailResponse,
    EmailRequest,
)
from ee.onyx.email.control_plane.sending import send
from ee.onyx.server.billing.billing_cache import invalidate_billing_cache
from ee.onyx.server.metrics.tenant_decommission_metrics import (
    inc_decommission_refused,
    inc_decommission_requested,
)
from ee.onyx.server.tenants.access import (
    control_plane_decommission_dep,
    control_plane_dep,
    control_plane_email_dep,
)
from ee.onyx.server.tenants.decommission import (
    check_decommission_eligibility,
    send_decommission_tenant_task,
)
from ee.onyx.server.tenants.deleting_tenants import unmark_tenant_deleting
from ee.onyx.server.tenants.models import (
    ProductGatingFullSyncRequest,
    ProductGatingRequest,
    ProductGatingResponse,
    TenantDataDeleteReport,
    TenantDataDeleteRequest,
    TenantDecommissionRequest,
    TenantDecommissionResponse,
    TenantUsageLimitState,
    TierUpdateRequest,
    TierUpdateResponse,
    UsageLimitOverridesPushRequest,
    UsageLimitOverridesPushResponse,
)
from ee.onyx.server.tenants.product_gating import (
    overwrite_full_gated_set,
    store_product_gating,
)
from ee.onyx.server.tenants.tenant_delete import (
    check_delete_allowed,
    clear_delete_queued,
    count_tenant_data,
    is_deletable_tenant_id,
    try_mark_delete_queued,
)
from ee.onyx.server.tenants.tier_management import update_tenant_tier
from ee.onyx.server.tenants.usage_limit_cache import store_tenant_usage_limit_state
from onyx.background.celery.versioned_apps.client import app as client_app
from onyx.configs.constants import (
    OnyxCeleryPriority,
    OnyxCeleryQueues,
    OnyxCeleryTask,
)
from onyx.db.engine.tenant_utils import tenant_schema_exists
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.utils.logger import setup_logger
from shared_configs.configs import IS_PLAYGROUND

logger = setup_logger()

router = APIRouter(prefix="/tenants")
email_router = APIRouter(prefix="/control-plane")

# Shorter than the control plane's hourly call, so a task no worker took is
# dropped before the next call queues another.
TENANT_DELETE_TASK_EXPIRES_S = 55 * 60


@router.post("/product-gating")
def gate_product(
    product_gating_request: ProductGatingRequest, _: None = Depends(control_plane_dep)
) -> ProductGatingResponse:
    """
    Gating the product means that the product is not available to the tenant.
    They will be directed to the billing page.
    We gate the product when their subscription has ended.
    """
    tenant_id = product_gating_request.tenant_id
    try:
        if not tenant_schema_exists(tenant_id):
            # Nothing to gate. The gated set stays as it is: the full sync
            # replaces it with the control plane's list.
            logger.info("Product gating skipped: tenant %s has no schema", tenant_id)
            return ProductGatingResponse(updated=False, error="Tenant not found")
        store_product_gating(tenant_id, product_gating_request.application_status)
        return ProductGatingResponse(updated=True, error=None)

    except Exception as e:
        logger.exception("Failed to gate product")
        return ProductGatingResponse(updated=False, error=str(e))


@router.post("/product-gating/full-sync")
def gate_product_full_sync(
    product_gating_request: ProductGatingFullSyncRequest,
    _: None = Depends(control_plane_dep),
) -> ProductGatingResponse:
    """
    Bulk operation to overwrite the entire gated tenant set.
    This replaces all currently gated tenants with the provided list.
    Gated tenants are not available to access the product and will be
    directed to the billing page when their subscription has ended.
    """
    try:
        overwrite_full_gated_set(product_gating_request.gated_tenant_ids)
        return ProductGatingResponse(updated=True, error=None)

    except Exception as e:
        logger.exception("Failed to gate products during full sync")
        return ProductGatingResponse(updated=False, error=str(e))


@router.post("/tier-update")
def update_tier(
    tier_update_request: TierUpdateRequest,
    _: None = Depends(control_plane_dep),
) -> TierUpdateResponse:
    try:
        update_tenant_tier(
            tier_update_request.tenant_id,
            tier_update_request.customer_tier,
            tier_update_request.trial_end,
        )
        # Drop the billing snapshot so usage-limit gating (trial API access,
        # indexing caps) sees the change now, not after the TTL backstop.
        invalidated = invalidate_billing_cache(tier_update_request.tenant_id)
    except Exception as e:
        logger.exception("Failed to apply tier update")
        return TierUpdateResponse(updated=False, error=str(e))

    if invalidated:
        return TierUpdateResponse(updated=True, error=None)
    # Reported as failed so the CP retries. The tier write is an idempotent
    # Redis SET, so a retry only re-attempts the drop.
    return TierUpdateResponse(
        updated=False,
        error="tier updated but billing cache invalidation failed",
    )


@router.post("/usage-limit-overrides")
def push_usage_limit_overrides(
    push_request: UsageLimitOverridesPushRequest,
    _: None = Depends(control_plane_dep),
) -> UsageLimitOverridesPushResponse:
    """Store a playground tenant's trial dates and overrides, for example after
    sales raise a limit, so the change applies at once. Each override replaces
    the plan's amount. It is not added to it."""
    if not IS_PLAYGROUND:
        return UsageLimitOverridesPushResponse(
            updated=False,
            error="Usage limit overrides are only used on the playground",
        )
    state = TenantUsageLimitState.model_validate(
        push_request.model_dump(exclude={"tenant_id"})
    )
    if store_tenant_usage_limit_state(push_request.tenant_id, state):
        return UsageLimitOverridesPushResponse(updated=True, error=None)
    # Reported as failed so the control plane retries. The write is idempotent.
    return UsageLimitOverridesPushResponse(
        updated=False, error="Usage limit cache write failed"
    )


@router.post("/decommission")
def decommission_tenant(
    decommission_request: TenantDecommissionRequest,
    response: Response,
    _: None = Depends(control_plane_decommission_dep),
) -> TenantDecommissionResponse:
    """Check that a tenant is gated and idle, then queue the deletion of its
    data plane records. With dry_run, report the result and change nothing."""
    tenant_id = decommission_request.tenant_id
    dry_run = decommission_request.dry_run
    inc_decommission_requested(dry_run)

    reason = check_decommission_eligibility(tenant_id)
    if reason is not None:
        inc_decommission_refused(stage="api", reason=reason.value)
        logger.info(
            "Decommission refused: tenant=%s reason=%s dry_run=%s",
            tenant_id,
            reason.value,
            dry_run,
        )
        if dry_run:
            return TenantDecommissionResponse(status="refused", reason=reason.value)
        raise OnyxError(
            OnyxErrorCode.CONFLICT,
            f"Tenant cannot be decommissioned: {reason.value}",
            extra={"status": "refused", "reason": reason.value},
        )

    if dry_run:
        return TenantDecommissionResponse(status="would_decommission", reason=None)

    send_decommission_tenant_task(tenant_id)
    logger.info("Decommission accepted: tenant=%s", tenant_id)
    response.status_code = 202
    return TenantDecommissionResponse(status="accepted", reason=None)


# Two paths remove tenants: this one on the playground and /decommission on
# Cloud. ENG-4890 tracks merging them once the playground is live and Cloud is
# scaled down.
@router.post("/data-delete")
def report_and_queue_tenant_delete(
    delete_request: TenantDataDeleteRequest,
    _: None = Depends(control_plane_dep),
) -> TenantDataDeleteReport:
    """Report what a tenant whose trial is over still has in each store, and
    queue a delete when something is left. The control plane calls it every
    hour until the report says "deleted"."""
    tenant_id = delete_request.tenant_id
    if not is_deletable_tenant_id(tenant_id):
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, "Not a deletable tenant id")

    counts = count_tenant_data(tenant_id)
    reason: str | None = None
    status: Literal["deleted", "in_progress", "refused"] = "in_progress"
    if counts.nothing_left():
        status = "deleted"
    else:
        reason = check_delete_allowed(tenant_id, counts.schema_shards)
        if reason is not None:
            status = "refused"
            # A tenant restored during a delete gets its scheduled work again.
            unmark_tenant_deleting(tenant_id)
    queued = status == "in_progress" and try_mark_delete_queued(tenant_id)
    if queued:
        try:
            client_app.send_task(
                OnyxCeleryTask.DELETE_TENANT_DATA,
                kwargs={"tenant_id": tenant_id},
                queue=OnyxCeleryQueues.TENANT_DELETE,
                priority=OnyxCeleryPriority.MEDIUM,
                expires=TENANT_DELETE_TASK_EXPIRES_S,
            )
        except Exception:
            clear_delete_queued(tenant_id)
            raise
    logger.info(
        "Tenant data delete %s: %s, reason=%s, queued=%s, left chunks=%s objects=%s keys=%s shards=%s catalog_rows=%s",
        tenant_id,
        status,
        reason,
        queued,
        counts.opensearch_chunks,
        counts.s3_objects,
        counts.redis_keys,
        counts.schema_shards,
        counts.catalog_rows,
    )
    return TenantDataDeleteReport(
        tenant_id=tenant_id, status=status, reason=reason, counts=counts
    )


@email_router.post("/emails")
def send_control_plane_email(
    email_request: EmailRequest, _: None = Depends(control_plane_email_dep)
) -> ControlPlaneEmailResponse:
    return send(email_request)
