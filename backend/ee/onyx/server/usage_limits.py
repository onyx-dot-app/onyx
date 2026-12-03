"""EE Usage limits - trial detection via billing information."""

from ee.onyx.server.billing.billing_cache import (
    billing_info_is_trial,
    cached_fetch_billing_information,
)
from ee.onyx.server.billing.models import TenantBillingPlan
from ee.onyx.server.tenants.models import BillingInformation
from onyx.utils.logger import setup_logger
from shared_configs.configs import MULTI_TENANT

logger = setup_logger()


def get_tenant_billing_plan(tenant_id: str) -> TenantBillingPlan:
    """The tenant's trial flag and seats, from the cached control-plane
    billing (see ``ee.onyx.server.billing.billing_cache``), so high-frequency
    callers like ``_check_chunk_usage_limit`` don't fan out to the control
    plane once per document batch. The usage-limit plan and the sandbox
    fair-use tier both read it, so they cannot disagree.

    Single tenant has no control-plane billing: not a trial, no seat count.
    A failed read counts as a trial (more restrictive = safer).
    """
    if not MULTI_TENANT:
        return TenantBillingPlan(is_trial=False)
    try:
        info = cached_fetch_billing_information(tenant_id)
    except Exception as e:
        logger.warning("Failed to fetch billing info for trial check: %s", e)
        return TenantBillingPlan(is_trial=True)
    if billing_info_is_trial(info) or not isinstance(info, BillingInformation):
        return TenantBillingPlan(is_trial=True)
    return TenantBillingPlan(is_trial=False, seats=info.seats)


def is_tenant_on_trial(tenant_id: str) -> bool:
    """Determine if a tenant is currently on a trial subscription."""
    return get_tenant_billing_plan(tenant_id).is_trial
