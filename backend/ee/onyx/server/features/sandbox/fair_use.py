"""EE tenant plan for the sandbox fair-use limits, from cloud billing."""

from ee.onyx.server.billing.billing_cache import (
    billing_info_is_trial,
    cached_fetch_billing_information,
)
from ee.onyx.server.tenants.models import BillingInformation
from onyx.server.features.sandbox.fair_use import SandboxTier, TenantSandboxPlan
from onyx.utils.logger import setup_logger
from shared_configs.configs import MULTI_TENANT

logger = setup_logger()


def get_tenant_sandbox_plan(tenant_id: str) -> TenantSandboxPlan:
    """A trial or a tenant with no subscription is non-paying; a paying
    tenant carries its seats. Reads the cached control-plane billing, as the
    trial check of the usage limits does. A failed read is non-paying, like
    that check."""
    if not MULTI_TENANT:
        return TenantSandboxPlan(tier=SandboxTier.PAYING)
    try:
        info = cached_fetch_billing_information(tenant_id)
    except Exception as e:
        logger.warning(
            "sandbox_fair_use_billing_read_failed tenant=%s: %s", tenant_id, e
        )
        return TenantSandboxPlan(tier=SandboxTier.NON_PAYING)
    if billing_info_is_trial(info) or not isinstance(info, BillingInformation):
        return TenantSandboxPlan(tier=SandboxTier.NON_PAYING)
    return TenantSandboxPlan(tier=SandboxTier.PAYING, seats=info.seats)
