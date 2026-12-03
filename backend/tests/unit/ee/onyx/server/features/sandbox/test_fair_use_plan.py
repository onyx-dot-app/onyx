"""The sandbox fair-use tier of a cloud tenant, from its cached billing."""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from ee.onyx.server.features.sandbox import fair_use
from ee.onyx.server.tenants.models import BillingInformation, SubscriptionStatusResponse
from onyx.server.features.sandbox.fair_use import SandboxTier, TenantSandboxPlan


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
def test_plan_from_billing(
    info: BillingInformation | SubscriptionStatusResponse,
    expected: TenantSandboxPlan,
) -> None:
    with (
        patch.object(fair_use, "MULTI_TENANT", True),
        patch.object(fair_use, "cached_fetch_billing_information", return_value=info),
    ):
        assert fair_use.get_tenant_sandbox_plan("t1") == expected


def test_failed_billing_read_is_non_paying() -> None:
    with (
        patch.object(fair_use, "MULTI_TENANT", True),
        patch.object(
            fair_use,
            "cached_fetch_billing_information",
            side_effect=RuntimeError("control plane down"),
        ),
    ):
        assert fair_use.get_tenant_sandbox_plan("t1").tier is SandboxTier.NON_PAYING


def test_single_tenant_is_paying() -> None:
    with patch.object(fair_use, "MULTI_TENANT", False):
        assert fair_use.get_tenant_sandbox_plan("t1") == TenantSandboxPlan(
            tier=SandboxTier.PAYING
        )
