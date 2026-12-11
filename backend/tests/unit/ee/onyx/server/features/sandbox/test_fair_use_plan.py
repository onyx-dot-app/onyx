"""The sandbox fair-use tier of a cloud tenant, from the billing plan that the
usage limits also read."""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from ee.onyx.server import usage_limits
from ee.onyx.server.tenants.models import BillingInformation, SubscriptionStatusResponse
from onyx.server.features.sandbox import fair_use
from onyx.server.features.sandbox.models import SandboxTier, TenantSandboxPlan
from onyx.utils.variable_functionality import global_version


def _billing(status: str, seats: int = 7) -> BillingInformation:
    now = datetime.now(timezone.utc)
    return BillingInformation(
        stripe_subscription_id="sub_123",
        status=status,
        current_period_start=now,
        current_period_end=now + timedelta(days=30),
        number_of_seats=seats,
        cancel_at_period_end=False,
        canceled_at=None,
        trial_start=None,
        trial_end=None,
        seats=seats,
        payment_method_enabled=True,
    )


@pytest.fixture
def cloud_ee() -> Generator[None, None, None]:
    """Run as EE on multi-tenant cloud, so `tenant_sandbox_plan` goes through
    the real `fetch_versioned_implementation` lookup."""
    was_ee = global_version.is_ee_version()
    global_version.set_ee()
    with patch.object(usage_limits, "MULTI_TENANT", True):
        yield
    if not was_ee:
        global_version.unset_ee()


@pytest.mark.parametrize(
    ("info", "expected"),
    [
        (_billing("active"), TenantSandboxPlan(tier=SandboxTier.PAYING, seats=7)),
        (_billing("trialing"), TenantSandboxPlan(tier=SandboxTier.NON_PAYING)),
        (
            SubscriptionStatusResponse(subscribed=False),
            TenantSandboxPlan(tier=SandboxTier.NON_PAYING),
        ),
    ],
)
def test_plan_from_billing_through_the_versioned_lookup(
    cloud_ee: None,  # noqa: ARG001
    info: BillingInformation | SubscriptionStatusResponse,
    expected: TenantSandboxPlan,
) -> None:
    with patch.object(
        usage_limits, "cached_fetch_billing_information", return_value=info
    ):
        assert fair_use.tenant_sandbox_plan("t1") == expected
        # The usage limits read the same plan.
        assert usage_limits.is_tenant_on_trial("t1") is (
            expected.tier is SandboxTier.NON_PAYING
        )


def test_failed_billing_read_is_non_paying_and_trial(cloud_ee: None) -> None:  # noqa: ARG001
    with patch.object(
        usage_limits,
        "cached_fetch_billing_information",
        side_effect=RuntimeError("control plane down"),
    ):
        assert fair_use.tenant_sandbox_plan("t1").tier is SandboxTier.NON_PAYING
        assert usage_limits.is_tenant_on_trial("t1") is True


def test_single_tenant_is_paying(cloud_ee: None) -> None:  # noqa: ARG001
    with patch.object(usage_limits, "MULTI_TENANT", False):
        assert fair_use.tenant_sandbox_plan("t1") == TenantSandboxPlan(
            tier=SandboxTier.PAYING
        )
