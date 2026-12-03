"""EE tenant plan for the sandbox fair-use limits, from cloud billing."""

from ee.onyx.server.usage_limits import get_tenant_billing_plan
from onyx.server.features.sandbox.models import SandboxTier, TenantSandboxPlan


def get_tenant_sandbox_plan(tenant_id: str) -> TenantSandboxPlan:
    """A trial (or no subscription, or a failed billing read) is non-paying;
    a paying tenant carries its seats. Same billing plan as the usage limits."""
    plan = get_tenant_billing_plan(tenant_id)
    if plan.is_trial:
        return TenantSandboxPlan(tier=SandboxTier.NON_PAYING)
    return TenantSandboxPlan(tier=SandboxTier.PAYING, seats=plan.seats)
