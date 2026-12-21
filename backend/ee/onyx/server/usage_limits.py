"""EE usage limits: trial detection from billing, and each playground
tenant's trial dates and overrides from the control plane."""

from datetime import datetime

from ee.onyx.server.billing.billing_cache import (
    billing_info_is_trial,
    cached_fetch_billing_information,
)
from ee.onyx.server.billing.models import TenantBillingPlan
from ee.onyx.server.tenants.models import BillingInformation
from ee.onyx.server.tenants.usage_limit_cache import (
    cached_tenant_limit_override,
    cached_tenant_trial_start,
    cached_tenant_usage_limit_state,
)
from onyx.configs.app_configs import DEV_MODE
from onyx.db.usage import UsageType
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.models import TrialDates
from onyx.utils.logger import setup_logger
from shared_configs.configs import IS_PLAYGROUND, MULTI_TENANT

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


def is_tenant_on_trial_strict(tenant_id: str) -> bool:
    """Whether the tenant is on a trial, for a write that takes a seat.

    ``is_tenant_on_trial`` reads an unreachable control plane and a missing
    subscription as a trial, which is the safe side for a usage limit and a
    free seat here. This one raises ``OnyxError``: ``SERVICE_UNAVAILABLE``
    when billing cannot be read, so the caller retries, and
    ``SEAT_LIMIT_EXCEEDED`` when there is no subscription to bill.
    """
    # Development has no control plane to read billing from, and a playground
    # team has no Stripe subscription. Neither can be billed a seat.
    if DEV_MODE or IS_PLAYGROUND:
        return is_tenant_on_trial(tenant_id)
    try:
        info = cached_fetch_billing_information(tenant_id)
    except Exception:
        logger.exception("Could not read billing for tenant %s", tenant_id)
        raise OnyxError(
            OnyxErrorCode.SERVICE_UNAVAILABLE,
            "Could not read the workspace's billing. Try again.",
        )
    if not isinstance(info, BillingInformation):
        raise OnyxError(
            OnyxErrorCode.SEAT_LIMIT_EXCEEDED,
            "Could not add a new seat: this workspace has no active subscription.",
        )
    return billing_info_is_trial(info)


def tenant_trial_start(tenant_id: str) -> datetime | None:
    """When the playground tenant's trial started, from the control plane.
    None if it is not known."""
    if not MULTI_TENANT:
        return None
    try:
        return cached_tenant_trial_start(tenant_id)
    except Exception as e:
        logger.warning("Failed to read the trial start of tenant %s: %s", tenant_id, e)
        return None


def tenant_trial_dates(tenant_id: str) -> TrialDates:
    """When the playground tenant's trial ends and when its data is deleted,
    from the control plane's shared entry, read each time: a sales extension
    moves both. The tier cache's trial end (tier_management.py) is the billing
    view of cloud trials. Unknown dates are None."""
    if not MULTI_TENANT:
        return TrialDates()
    try:
        state = cached_tenant_usage_limit_state(tenant_id)
    except Exception as e:
        logger.warning("Failed to read the trial dates of tenant %s: %s", tenant_id, e)
        return TrialDates()
    return TrialDates(end=state.trial_end, delete_at=state.delete_at)


def tenant_limit_override(tenant_id: str, usage_type: UsageType) -> int | None:
    """The playground tenant's override for one usage type, from the control
    plane. None if it has none or it cannot be read: the plan's amount applies."""
    if not MULTI_TENANT:
        return None
    try:
        return cached_tenant_limit_override(tenant_id, usage_type)
    except Exception as e:
        logger.warning("Failed to read the overrides of tenant %s: %s", tenant_id, e)
        return None
