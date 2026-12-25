"""Tier resolution.

Every paid deployment is ENTERPRISE, whichever `customer_tier` the control
plane or the license carries. Every cloud tenant is ENTERPRISE, in a trial
or not. Self-hosted is ENTERPRISE while it holds a license that is not gated.
"""

from __future__ import annotations

from sqlalchemy.exc import ProgrammingError, SQLAlchemyError

from ee.onyx.db.license import read_license_cache, refresh_license_cache
from onyx.cache.interface import CACHE_TRANSIENT_ERRORS
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import AccessType
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.settings.models import ApplicationStatus, Tier
from onyx.server.settings.tier_order import tier_at_least
from onyx.utils.logger import setup_logger
from shared_configs.configs import MULTI_TENANT

logger = setup_logger()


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
    return Tier.ENTERPRISE


def _self_hosted_tier() -> Tier:
    try:
        cached = read_license_cache()
    except CACHE_TRANSIENT_ERRORS as e:
        # Treat cache failure as a miss so the existing DB-fallback path
        # below still has a chance to resolve the correct tier.
        logger.warning("Self-hosted tier: license cache read failed: %s", e)
        cached = None

    if cached is not None:
        metadata = cached.metadata
    else:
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


def get_tier() -> Tier:
    # Every cloud tenant is ENTERPRISE, trial or paid, so cloud needs no lookup.
    if MULTI_TENANT:
        return Tier.ENTERPRISE
    return _self_hosted_tier()


def require_enterprise_tier_for_sync_access(access_type: AccessType) -> None:
    """Raise FEATURE_NOT_AVAILABLE if SYNC access is requested below ENTERPRISE.

    Auto-permission-sync requires connector-side permission tracking, which
    is an Enterprise feature. Failing at create/edit time means cc-pairs with
    SYNC access only exist on tenants that can actually run the sync —
    instead of letting the row land and silently never sync.
    """
    if not access_type.is_perm_synced():
        return
    if not tier_at_least(get_tier(), Tier.ENTERPRISE):
        raise OnyxError(
            OnyxErrorCode.FEATURE_NOT_AVAILABLE,
            "Auto-sync access requires the Enterprise plan.",
        )


def require_enterprise_tier_for_personal_access(access_type: AccessType) -> None:
    """Raise FEATURE_NOT_AVAILABLE if PERSONAL access is requested below
    ENTERPRISE. Owner-only connectors are an Enterprise feature."""
    if access_type != AccessType.PERSONAL:
        return
    if not tier_at_least(get_tier(), Tier.ENTERPRISE):
        raise OnyxError(
            OnyxErrorCode.FEATURE_NOT_AVAILABLE,
            "Owner-only access requires the Enterprise plan.",
        )


def require_enterprise_tier_for_connector_group_restrictions() -> None:
    """Gate turning on data-access group restrictions for perm-synced
    connectors. Groups and perm sync are Enterprise features, so the setting
    would be inert below that."""
    if not tier_at_least(get_tier(), Tier.ENTERPRISE):
        raise OnyxError(
            OnyxErrorCode.FEATURE_NOT_AVAILABLE,
            "Group restrictions on permission-synced connectors require the "
            "Enterprise plan.",
        )


def require_enterprise_tier_for_multi_sso() -> None:
    """Gate a second simultaneously enabled SSO provider to Enterprise. A
    single enabled provider works at every tier."""
    if not tier_at_least(get_tier(), Tier.ENTERPRISE):
        raise OnyxError(
            OnyxErrorCode.FEATURE_NOT_AVAILABLE,
            "Multiple enabled SSO providers require the Enterprise plan.",
        )
