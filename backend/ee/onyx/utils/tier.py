"""Per-tenant tier resolution.

Every paid deployment is ENTERPRISE, whichever `customer_tier` the control
plane or the license carries.
Cloud: Redis HGET → CP lazy-refresh on miss → ENTERPRISE fallback.
Self-hosted: license_payload.customer_tier (legacy licenses lacking the
field default to ENTERPRISE).

Trial state never changes the resolved tier: a trialing tenant gets exactly
the feature set it will hold when the trial expires. Both writers of the
cache entry (the CP tier push and the lazy refresh) carry `trial_end` so the
cached shape stays uniform. Resolution never reads it.
"""

from __future__ import annotations

from datetime import datetime

import requests
from sqlalchemy.exc import ProgrammingError, SQLAlchemyError

from ee.onyx.db.license import get_cached_license_metadata, refresh_license_cache
from ee.onyx.server.license.models import CustomerTier
from ee.onyx.server.tenants.billing import fetch_billing_information
from ee.onyx.server.tenants.models import BillingInformation, SubscriptionStatusResponse
from ee.onyx.server.tenants.tier_management import (
    get_cached_tier,
    has_recent_tenant_tier_miss,
    mark_tenant_tier_miss,
    update_tenant_tier,
)
from onyx.cache.interface import CACHE_TRANSIENT_ERRORS
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import AccessType
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.settings.models import ApplicationStatus, Tier
from onyx.server.settings.tier_order import tier_at_least
from onyx.utils.logger import setup_logger
from shared_configs.configs import MULTI_TENANT, POSTGRES_DEFAULT_SCHEMA
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()


_CUSTOMER_TIER_TO_TIER: dict[CustomerTier, Tier] = {
    CustomerTier.BUSINESS: Tier.ENTERPRISE,
    CustomerTier.ENTERPRISE: Tier.ENTERPRISE,
}


def _cloud_tier(customer_tier: CustomerTier) -> Tier:
    return _CUSTOMER_TIER_TO_TIER.get(customer_tier, Tier.ENTERPRISE)


def tier_from_license_metadata(metadata: object | None) -> Tier:
    """Map a cached LicenseMetadata to a Tier.

    Shared by `_self_hosted_tier()` and `apply_license_status_to_settings`
    so they don't both have to read Redis when one already has the metadata
    in hand.
    """
    if metadata is None:
        return Tier.COMMUNITY
    status = getattr(metadata, "status", None)  # ods: ignore[getattr]
    if status == ApplicationStatus.GATED_ACCESS:
        return Tier.COMMUNITY
    customer_tier = getattr(metadata, "customer_tier", None)  # ods: ignore[getattr]
    if not isinstance(customer_tier, CustomerTier):
        # None (legacy license) or unrecognized -> ENTERPRISE for back-compat.
        return Tier.ENTERPRISE
    return _CUSTOMER_TIER_TO_TIER[customer_tier]


def _self_hosted_tier() -> Tier:
    try:
        metadata = get_cached_license_metadata()
    except CACHE_TRANSIENT_ERRORS as e:
        # Treat cache failure as a miss so the existing DB-fallback path
        # below still has a chance to resolve the correct tier.
        logger.warning("Self-hosted tier: license cache read failed: %s", e)
        metadata = None

    if metadata is None:
        try:
            with get_session_with_current_tenant() as db_session:
                metadata = refresh_license_cache(db_session)
        except ProgrammingError as e:
            # Missing table in incomplete schema (e.g. missing license table)
            logger.warning("Self-hosted tier: license table missing: %s", e)
            return Tier.COMMUNITY
        except SQLAlchemyError as e:
            logger.warning("Self-hosted tier: license DB read failed: %s", e)
            return Tier.COMMUNITY

    return tier_from_license_metadata(metadata)


def _extract_billing_state(
    billing: BillingInformation | SubscriptionStatusResponse,
) -> tuple[CustomerTier, datetime | None] | None:
    customer_tier = getattr(billing, "customer_tier", None)  # ods: ignore[getattr]
    if customer_tier is None:
        return None
    trial_end = getattr(billing, "trial_end", None)  # ods: ignore[getattr]
    if not isinstance(trial_end, datetime):
        trial_end = None
    elif trial_end.tzinfo is None or trial_end.tzinfo.utcoffset(trial_end) is None:
        logger.warning("CP returned naive trial_end; dropping: %r", trial_end)
        trial_end = None
    return customer_tier, trial_end


def _lazy_refresh_from_cp(
    tenant_id: str,
) -> tuple[CustomerTier, datetime | None] | None:
    billing = fetch_billing_information(tenant_id)
    state = _extract_billing_state(billing)
    if state is None and not (
        isinstance(billing, SubscriptionStatusResponse) and not billing.subscribed
    ):
        raise ValueError("Control-plane response has no customer tier")
    return state


def get_tier(tenant_id: str | None = None) -> Tier:
    if not MULTI_TENANT:
        return _self_hosted_tier()

    tid = tenant_id or get_current_tenant_id()

    if tid == POSTGRES_DEFAULT_SCHEMA:
        return Tier.ENTERPRISE

    try:
        cached = get_cached_tier(tid)
        recent_miss = cached is None and has_recent_tenant_tier_miss(tid)
    except CACHE_TRANSIENT_ERRORS as e:
        # Don't try CP either — likely a wider outage; keep failures cheap.
        logger.warning(
            "Tier Redis read failed for tenant %s; falling back to ENTERPRISE: %s",
            tid,
            e,
        )
        return Tier.ENTERPRISE

    if cached is not None:
        return _cloud_tier(cached.customer_tier)

    if recent_miss:
        return Tier.ENTERPRISE

    try:
        fresh = _lazy_refresh_from_cp(tid)
    except (requests.RequestException, ValueError, TypeError) as e:
        logger.warning("Tier lazy-refresh failed for tenant %s: %s", tid, e)
        return Tier.ENTERPRISE
    if fresh is not None:
        fresh_tier, fresh_trial_end = fresh
        try:
            update_tenant_tier(tid, fresh_tier, fresh_trial_end)
        except CACHE_TRANSIENT_ERRORS as e:
            logger.warning(
                "Tier Redis write failed for tenant %s after CP refresh: %s",
                tid,
                e,
            )
        return _cloud_tier(fresh_tier)

    try:
        mark_tenant_tier_miss(tid)
    except CACHE_TRANSIENT_ERRORS as e:
        logger.warning("Tier miss marker write failed for tenant %s: %s", tid, e)
    return Tier.ENTERPRISE


def require_business_tier_for_sync_access(access_type: AccessType) -> None:
    """Raise FEATURE_NOT_AVAILABLE if SYNC access is requested below BUSINESS.

    Auto-permission-sync requires connector-side permission tracking, which
    is a Business+ feature. Failing at create/edit time means cc-pairs with
    SYNC access only exist on tenants that can actually run the sync —
    instead of letting the row land and silently never sync.
    """
    if not access_type.is_perm_synced():
        return
    if not tier_at_least(get_tier(), Tier.BUSINESS):
        raise OnyxError(
            OnyxErrorCode.FEATURE_NOT_AVAILABLE,
            "Auto-sync access requires the Business or Enterprise plan.",
        )


def require_business_tier_for_personal_access(access_type: AccessType) -> None:
    """Raise FEATURE_NOT_AVAILABLE if PERSONAL access is requested below
    BUSINESS. Owner-only connectors are a Business+ feature."""
    if access_type != AccessType.PERSONAL:
        return
    if not tier_at_least(get_tier(), Tier.BUSINESS):
        raise OnyxError(
            OnyxErrorCode.FEATURE_NOT_AVAILABLE,
            "Owner-only access requires the Business or Enterprise plan.",
        )


def require_business_tier_for_connector_group_restrictions() -> None:
    """Gate turning on data-access group restrictions for perm-synced
    connectors. Groups and perm sync are Business+, so the setting would be
    inert below that."""
    if not tier_at_least(get_tier(), Tier.BUSINESS):
        raise OnyxError(
            OnyxErrorCode.FEATURE_NOT_AVAILABLE,
            "Group restrictions on permission-synced connectors require the "
            "Business or Enterprise plan.",
        )


def require_business_tier_for_multi_sso() -> None:
    """Gate a second simultaneously enabled SSO provider to Business or
    above. A single enabled provider works at every tier."""
    if not tier_at_least(get_tier(), Tier.BUSINESS):
        raise OnyxError(
            OnyxErrorCode.FEATURE_NOT_AVAILABLE,
            "Multiple enabled SSO providers require the Business or Enterprise plan.",
        )
