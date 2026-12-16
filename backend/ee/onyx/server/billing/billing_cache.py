"""Redis-backed cache for control-plane billing lookups.

Without this cache, every document batch processed by a large indexing run
fires a `/billing-information` request at the control plane (via
`_check_chunk_usage_limit` → `check_usage_and_raise` → `is_tenant_on_trial`
→ `fetch_billing_information`). One legitimately-indexing tenant can thus
single-handedly dominate control-plane load.

Granularity is per-tenant `BillingInformation | SubscriptionStatusResponse`;
``cached_is_tenant_on_trial`` derives the trial flag from the same cached
entry so the two views cannot drift.

Fallback order on every call:
  1. Redis hit  → return the cached payload.
  2. Redis miss → control-plane fetch, write through, return.
  3. Redis error (read or write) → log and fall through to an uncached
     control-plane fetch. Preserves availability when Redis blips.
"""

import json
from datetime import datetime, timezone
from typing import Any

from pydantic import ValidationError

from ee.onyx.server.tenants.billing import fetch_billing_information
from ee.onyx.server.tenants.models import BillingInformation, SubscriptionStatusResponse
from onyx.cache.factory import get_shared_cache_backend
from onyx.cache.interface import CACHE_TRANSIENT_ERRORS
from onyx.configs.app_configs import BILLING_CACHE_TTL_SECONDS
from onyx.utils.logger import setup_logger
from shared_configs.configs import MULTI_TENANT

logger = setup_logger()

BILLING_CACHE_KEY = "billing:info:{tenant_id}"

_TRIAL_STATUSES: frozenset[str] = frozenset({"trialing"})

# Discriminator used to round-trip the union return type through Redis without
# losing the BillingInformation vs SubscriptionStatusResponse distinction.
_TYPE_BILLING = "billing"
_TYPE_STATUS = "status"


def _cache_key(tenant_id: str) -> str:
    return BILLING_CACHE_KEY.format(tenant_id=tenant_id)


def _serialize(info: BillingInformation | SubscriptionStatusResponse) -> str:
    kind = _TYPE_BILLING if isinstance(info, BillingInformation) else _TYPE_STATUS
    envelope: dict[str, Any] = {
        "type": kind,
        "payload": info.model_dump(mode="json"),
    }
    return json.dumps(envelope)


def _deserialize(raw: bytes | str) -> BillingInformation | SubscriptionStatusResponse:
    envelope = json.loads(raw)
    if not isinstance(envelope, dict):
        raise ValueError("Billing cache envelope must be a JSON object.")

    kind = envelope.get("type")

    payload = envelope.get("payload")
    if payload is None:
        payload_dict: dict[str, Any] = {}
    elif isinstance(payload, dict):
        payload_dict = payload
    else:
        raise ValueError("Billing cache payload must be a JSON object.")

    if kind == _TYPE_BILLING:
        return BillingInformation(**payload_dict)
    if kind == _TYPE_STATUS:
        return SubscriptionStatusResponse(**payload_dict)
    raise ValueError(f"Unknown billing cache envelope type: {kind!r}")


def cached_fetch_billing_information(
    tenant_id: str,
) -> BillingInformation | SubscriptionStatusResponse:
    """Return billing info for a tenant, preferring the per-tenant Redis
    entry over a control-plane round-trip. Writes the entry on miss with
    ``BILLING_CACHE_TTL_SECONDS`` TTL.

    Cloud-only: there is no control-plane billing in single-tenant
    deployments, so callers must already be on the multi-tenant path. Fail
    loudly rather than silently open a Redis/control-plane connection that a
    Lite deployment may not have.
    """
    if not MULTI_TENANT:
        raise RuntimeError(
            "cached_fetch_billing_information is cloud-only; gate callers on MULTI_TENANT"
        )

    cache = get_shared_cache_backend()
    key = _cache_key(tenant_id)

    try:
        raw = cache.get(key)
    except CACHE_TRANSIENT_ERRORS as e:
        logger.warning(
            "billing cache read failed for tenant %s, falling through to CP: %s",
            tenant_id,
            e,
        )
        return fetch_billing_information(tenant_id)

    if raw:
        try:
            return _deserialize(raw)
        except (json.JSONDecodeError, ValueError, ValidationError) as e:
            # Corrupt or schema-drifted entry — discard and refetch. Pydantic
            # ``ValidationError`` is NOT a subclass of ``ValueError`` in v2,
            # so it must be caught explicitly; otherwise a schema change to
            # ``BillingInformation`` leaves every subsequent read failing for
            # the full TTL without ever reaching the refetch/overwrite below.
            logger.warning(
                "billing cache entry for tenant %s unparseable, refetching: %s",
                tenant_id,
                e,
            )

    info = fetch_billing_information(tenant_id)

    try:
        cache.set(key, _serialize(info), ex=BILLING_CACHE_TTL_SECONDS)
    except CACHE_TRANSIENT_ERRORS as e:
        logger.warning("billing cache write failed for tenant %s: %s", tenant_id, e)

    return info


def has_workspace_subscription(tenant_id: str, *, payment_confirmed: bool) -> bool:
    """Require a current Stripe subscription or an unexpired trial."""
    if not MULTI_TENANT:
        return False
    try:
        billing = cached_fetch_billing_information(tenant_id)
    except Exception:
        logger.warning("Could not verify subscription for managed OAuth")
        return False
    now = datetime.now(timezone.utc)
    if (
        not isinstance(billing, BillingInformation)
        or not billing.stripe_subscription_id
        or billing.number_of_seats < 1
        or billing.current_period_start.tzinfo is None
        or billing.current_period_end.tzinfo is None
        or not billing.current_period_start <= now < billing.current_period_end
    ):
        return False
    if billing.status == "trialing":
        return (
            billing.trial_start is not None
            and billing.trial_end is not None
            and billing.trial_start.tzinfo is not None
            and billing.trial_end.tzinfo is not None
            and billing.trial_start <= now < billing.trial_end
        )
    return payment_confirmed and billing.status == "active"


def cached_is_tenant_on_trial(tenant_id: str) -> bool:
    """Cached equivalent of the trial check. Derived from the same cache
    entry as ``cached_fetch_billing_information`` so the boolean and the
    full billing object cannot drift.
    """
    if not MULTI_TENANT:
        # No control-plane billing in single-tenant; trial limits don't apply.
        return False

    return billing_info_is_trial(cached_fetch_billing_information(tenant_id))


def billing_info_is_trial(
    info: BillingInformation | SubscriptionStatusResponse,
) -> bool:
    """Whether billing info is a trial. No subscription on record counts as a
    trial (matches legacy behaviour in
    ``ee.onyx.server.usage_limits.is_tenant_on_trial``)."""
    if isinstance(info, SubscriptionStatusResponse):
        return True
    return info.status in _TRIAL_STATUSES


def invalidate_billing_cache(tenant_id: str) -> bool:
    """Drop one tenant's cached entry so the next read refetches from the CP.
    Safe when no entry exists. Returns False when the delete failed and the
    stale entry may survive until its TTL, True otherwise (no-op included).
    """
    if not MULTI_TENANT:
        return True

    try:
        get_shared_cache_backend().delete(_cache_key(tenant_id))
        return True
    except CACHE_TRANSIENT_ERRORS as e:
        logger.warning(
            "billing cache invalidate failed for tenant %s: %s", tenant_id, e
        )
        return False
