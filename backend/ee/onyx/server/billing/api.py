"""Unified Billing API endpoints.

These endpoints provide Stripe billing functionality for both cloud and
self-hosted deployments. The service layer routes requests appropriately:

- Self-hosted: Routes through cloud data plane proxy
  Flow: Backend /admin/billing/* → Cloud DP /proxy/* → Control plane

- Cloud (MULTI_TENANT): Routes directly to control plane
  Flow: Backend /admin/billing/* → Control plane

License claiming is handled separately by /license/claim endpoint (self-hosted only).

Migration Note (ENG-3533):
This /admin/billing/* API replaces the older /tenants/* billing endpoints:
- /tenants/billing-information            -> /admin/billing/billing-information
- /tenants/create-customer-portal-session -> /admin/billing/create-customer-portal-session
- /tenants/create-subscription-session    -> /admin/billing/create-checkout-session
- /tenants/stripe-publishable-key         -> /admin/billing/stripe-publishable-key

See: https://linear.app/onyx-app/issue/ENG-3533/migrate-tenantsbilling-adminbilling
"""

import asyncio

import httpx
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session

from ee.onyx.db.license import get_license, get_used_seats
from ee.onyx.server.billing.billing_cache import (
    invalidate_billing_cache as invalidate_indexing_trial_cache,
)
from ee.onyx.server.billing.models import (
    SELF_SERVE_CLOSED_DETAIL,
    BillingInformationResponse,
    CreateCheckoutSessionRequest,
    CreateCheckoutSessionResponse,
    CreateCustomerPortalSessionRequest,
    CreateCustomerPortalSessionResponse,
    EndTrialResponse,
    SeatUpdateRequest,
    SeatUpdateResponse,
    StripePublishableKeyResponse,
    SubscriptionStatusResponse,
)
from ee.onyx.server.billing.service import (
    create_checkout_session as create_checkout_service,
)
from ee.onyx.server.billing.service import (
    create_customer_portal_session as create_portal_service,
)
from ee.onyx.server.billing.service import end_trial as end_trial_service
from ee.onyx.server.billing.service import (
    get_billing_information as get_billing_service,
)
from ee.onyx.server.billing.service import update_seat_count as update_seat_service
from ee.onyx.utils.license import clear_claim_cooldown, verify_license_signature
from onyx.auth.permissions import require_permission
from onyx.auth.users import User
from onyx.cache.factory import get_cache_backend, get_shared_cache_backend
from onyx.cache.interface import CACHE_TRANSIENT_ERRORS, CacheBackend
from onyx.configs.app_configs import (
    STRIPE_PUBLISHABLE_KEY_OVERRIDE,
    STRIPE_PUBLISHABLE_KEY_URL,
    WEB_DOMAIN,
)
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import Permission
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.utils.logger import setup_logger
from shared_configs.configs import MULTI_TENANT
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

router = APIRouter(prefix="/admin/billing")

# Cache for Stripe publishable key to avoid hitting S3 on every request
_stripe_publishable_key_cache: str | None = None
_stripe_key_lock = asyncio.Lock()

# Redis key for billing circuit breaker (self-hosted only)
# When set, billing requests to Stripe are disabled until user manually retries
BILLING_CIRCUIT_BREAKER_KEY = "billing_circuit_open"
# Circuit breaker auto-expires after 1 hour (user can manually retry sooner)
BILLING_CIRCUIT_BREAKER_TTL_SECONDS = 3600

# Cache for /billing-information responses. Self-hosted instances hit this
# admin endpoint on every billing-page load, which in turn proxies to the
# cloud data plane. A short shared Redis cache absorbs the polling without
# affecting Stripe-driven invalidation (handled by /seats/update + webhooks).
BILLING_INFO_CACHE_KEY = "billing-information:v1"
BILLING_INFO_CACHE_TTL_SECONDS = 300


def _is_billing_circuit_open() -> bool:
    """Check if the billing circuit breaker is open (self-hosted only)."""
    if MULTI_TENANT:
        return False
    try:
        cache = get_shared_cache_backend()
        is_open = bool(cache.exists(BILLING_CIRCUIT_BREAKER_KEY))
        logger.debug(
            "Circuit breaker check: key=%s, is_open=%s",
            BILLING_CIRCUIT_BREAKER_KEY,
            is_open,
        )
        return is_open
    except Exception as e:
        logger.error("Failed to check circuit breaker: %s", e)
        return False


def _open_billing_circuit() -> None:
    """Open the billing circuit breaker after a failure (self-hosted only)."""
    if MULTI_TENANT:
        return
    try:
        cache = get_shared_cache_backend()
        cache.set(
            BILLING_CIRCUIT_BREAKER_KEY,
            "1",
            ex=BILLING_CIRCUIT_BREAKER_TTL_SECONDS,
        )
        exists = cache.exists(BILLING_CIRCUIT_BREAKER_KEY)
        logger.warning(
            "Billing circuit breaker opened (TTL=%ss, verified=%s). Stripe billing requests are disabled until manually reset.",
            BILLING_CIRCUIT_BREAKER_TTL_SECONDS,
            exists,
        )
    except Exception as e:
        logger.error("Failed to open circuit breaker: %s", e)


def _close_billing_circuit() -> None:
    """Close the billing circuit breaker (re-enable Stripe requests)."""
    if MULTI_TENANT:
        return
    try:
        cache = get_shared_cache_backend()
        cache.delete(BILLING_CIRCUIT_BREAKER_KEY)
        logger.info(
            "Billing circuit breaker closed. Stripe billing requests re-enabled."
        )
    except Exception as e:
        logger.error("Failed to close circuit breaker: %s", e)


def _get_license_data(db_session: Session) -> str | None:
    """Get license data from database if exists (self-hosted only)."""
    if MULTI_TENANT:
        return None
    license_record = get_license(db_session)
    license_data = license_record.license_data if license_record else None
    # Return the connection to the pool. The handlers do no more database work,
    # and with the PostgreSQL cache their cache calls need a connection too.
    db_session.close()
    return license_data


def _names_a_tenant(license_data: str | None) -> bool:
    """True for a signed license that names a tenant. Expiry is not checked:
    renewal is for a lapsed license."""
    if not license_data:
        return False
    try:
        payload = verify_license_signature(license_data)
    except ValueError:
        return False
    return bool(payload.tenant_id.strip())


def _get_tenant_id() -> str | None:
    """Get tenant ID for cloud deployments."""
    if MULTI_TENANT:
        return get_current_tenant_id()
    return None


@router.post("/create-checkout-session")
async def create_checkout_session(
    request: CreateCheckoutSessionRequest | None = None,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> CreateCheckoutSessionResponse:
    """Create a Stripe checkout session to renew a subscription.

    The existing license (self-hosted) or tenant_id (cloud) names the tenant.
    The control plane refuses a request that names none.

    After checkout completion:
    - Self-hosted: Use /license/claim to retrieve the license
    - Cloud: Subscription is automatically activated
    """
    license_data = _get_license_data(db_session)
    tenant_id = _get_tenant_id()
    if tenant_id is None and not _names_a_tenant(license_data):
        raise OnyxError(OnyxErrorCode.UNAUTHORIZED, SELF_SERVE_CLOSED_DETAIL)
    billing_period = request.billing_period if request else "monthly"
    seats = request.seats if request else None
    email = request.email if request else None

    if seats is not None:
        used_seats = get_used_seats(tenant_id)
        if seats < used_seats:
            raise OnyxError(
                OnyxErrorCode.VALIDATION_ERROR,
                f"Cannot subscribe with fewer seats than current usage. "
                f"You have {used_seats} active users/integrations but requested {seats} seats.",
            )

    # Build redirect URL for after checkout completion
    redirect_url = f"{WEB_DOMAIN}/admin/billing?checkout=success"

    result = await create_checkout_service(
        billing_period=billing_period,
        seats=seats,
        email=email,
        license_data=license_data,
        redirect_url=redirect_url,
        tenant_id=tenant_id,
    )

    # Force the next /billing-information read to hit the live service so the
    # post-checkout subscription snapshot isn't delayed by the cache.
    invalidate_billing_info_cache()

    return result


@router.post("/create-customer-portal-session")
async def create_customer_portal_session(
    request: CreateCustomerPortalSessionRequest | None = None,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> CreateCustomerPortalSessionResponse:
    """Create a Stripe customer portal session for managing subscription.

    Requires existing license (self-hosted) or active tenant (cloud).
    """
    license_data = _get_license_data(db_session)
    tenant_id = _get_tenant_id()

    # Self-hosted requires license
    if not MULTI_TENANT and not license_data:
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, "No license found")

    return_url = request.return_url if request else f"{WEB_DOMAIN}/admin/billing"

    return await create_portal_service(
        license_data=license_data,
        return_url=return_url,
        tenant_id=tenant_id,
        flow_type=request.flow_type if request else None,
    )


def _billing_cache_client() -> CacheBackend | None:
    """Best-effort cache backend for the billing-info cache.

    Cloud uses the tenant-prefixed backend so cache entries are isolated per
    tenant. Self-hosted is single-tenant; the shared backend is fine.
    Returns None on any failure so the caller falls through to a live
    fetch — matches the broad guard used by ``_is_billing_circuit_open``
    in this same file.
    """
    try:
        if MULTI_TENANT:
            return get_cache_backend(tenant_id=get_current_tenant_id())
        return get_shared_cache_backend()
    except Exception as exc:
        logger.warning("Billing info cache client unavailable: %s", exc)
        return None


def invalidate_billing_info_cache() -> None:
    """Drop the cached billing entries once the subscription is known to have moved.

    Best-effort. Busts the 5-min admin /billing-information entry, plus (cloud
    only) the per-tenant trial-status entry that usage limits read via
    ``cached_is_tenant_on_trial``. Without this a trial→paid conversion keeps
    usage limits on stale trial status for up to a full TTL.
    """
    cache = _billing_cache_client()
    if cache is not None:
        try:
            cache.delete(BILLING_INFO_CACHE_KEY)
        except CACHE_TRANSIENT_ERRORS as exc:
            logger.warning("Billing info cache invalidation failed: %s", exc)

    if MULTI_TENANT:
        invalidate_indexing_trial_cache(get_current_tenant_id())


@router.get("/billing-information")
async def get_billing_information(
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> BillingInformationResponse | SubscriptionStatusResponse:
    """Get billing information for the current subscription.

    Returns subscription status and details from Stripe.
    For self-hosted: If the circuit breaker is open (previous failure),
    returns a 503 error without making the request.

    A 5-minute Redis cache absorbs admin-page polling so each instance does
    not re-proxy every poll through the cloud data plane. Mutations
    (`/seats/update`) bust the cache.
    """
    license_data = _get_license_data(db_session)
    tenant_id = _get_tenant_id()

    # Self-hosted without license = no subscription
    if not MULTI_TENANT and not license_data:
        return SubscriptionStatusResponse(subscribed=False)

    # Check circuit breaker (self-hosted only)
    if _is_billing_circuit_open():
        raise OnyxError(
            OnyxErrorCode.SERVICE_UNAVAILABLE,
            "Stripe connection temporarily disabled. Click 'Connect to Stripe' to retry.",
        )

    cache = _billing_cache_client()
    if cache is not None:
        try:
            cached = cache.get(BILLING_INFO_CACHE_KEY)
        except CACHE_TRANSIENT_ERRORS as exc:
            logger.warning("Billing info cache read failed: %s", exc)
            cached = None
        if cached is not None:
            try:
                return BillingInformationResponse.model_validate_json(cached)
            except ValidationError:
                # Stale schema or partial write — try SubscriptionStatusResponse
                # before falling through to a live fetch.
                try:
                    return SubscriptionStatusResponse.model_validate_json(cached)
                except ValidationError as exc:
                    logger.warning("Billing info cache deserialize failed: %s", exc)

    try:
        result = await get_billing_service(
            license_data=license_data,
            tenant_id=tenant_id,
        )
    except OnyxError as e:
        # Open circuit breaker on connection failures (self-hosted only)
        if e.status_code in (
            OnyxErrorCode.BAD_GATEWAY.status_code,
            OnyxErrorCode.SERVICE_UNAVAILABLE.status_code,
            OnyxErrorCode.GATEWAY_TIMEOUT.status_code,
        ):
            _open_billing_circuit()
        raise

    if cache is not None:
        try:
            cache.set(
                BILLING_INFO_CACHE_KEY,
                result.model_dump_json(),
                ex=BILLING_INFO_CACHE_TTL_SECONDS,
            )
        except CACHE_TRANSIENT_ERRORS as exc:
            logger.warning("Billing info cache write failed: %s", exc)

    return result


@router.post("/seats/update")
async def update_seats(
    request: SeatUpdateRequest,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SeatUpdateResponse:
    """Update the seat count for the current subscription.

    Handles Stripe proration and license regeneration via control plane.
    For self-hosted, the frontend should call /license/claim after a short delay
    to fetch the regenerated license.
    """
    license_data = _get_license_data(db_session)
    tenant_id = _get_tenant_id()

    # Self-hosted requires license
    if not MULTI_TENANT and not license_data:
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, "No license found")

    used_seats = get_used_seats(tenant_id)
    if request.new_seat_count < used_seats:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            f"Cannot reduce seats below current usage. "
            f"You have {used_seats} active users/integrations but requested {request.new_seat_count} seats.",
        )

    # Note: Don't store license here - the control plane may still be processing
    # the subscription update. The frontend should call /license/claim after a
    # short delay to get the freshly generated license.
    result = await update_seat_service(
        new_seat_count=request.new_seat_count,
        license_data=license_data,
        tenant_id=tenant_id,
    )

    # Bust the billing-info cache so the new seat count is visible on the
    # next /billing-information read.
    invalidate_billing_info_cache()
    # The follow-up claim carries this write's reissued license, so it must not
    # be turned away by a cooldown a sync moments earlier had started.
    clear_claim_cooldown()

    return result


@router.post("/end-trial")
async def end_trial(
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
) -> EndTrialResponse:
    """End the current trial immediately and charge the customer's card.

    Cloud-only. The control plane sets `trial_end="now"` on the Stripe
    subscription; Stripe attempts to charge the attached payment method, and
    the resulting webhook transitions the subscription to active.

    Returns 402 (forwarded from the control plane) when no payment method is
    attached. The frontend handles that by routing to the customer portal.
    """
    if not MULTI_TENANT:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "End-trial is only available for cloud deployments",
        )

    tenant_id = _get_tenant_id()
    result = await end_trial_service(tenant_id=tenant_id)

    # Bust the billing-info cache so the post-trial subscription state is
    # visible on the next /billing-information read.
    invalidate_billing_info_cache()

    return result


@router.get("/stripe-publishable-key")
async def get_stripe_publishable_key() -> StripePublishableKeyResponse:
    """Fetch the Stripe publishable key.

    Priority: env var override (for testing) > S3 bucket (production).
    This endpoint is public (no auth required) since publishable keys are safe to expose.
    The key is cached in memory to avoid hitting S3 on every request.
    """
    global _stripe_publishable_key_cache

    # Fast path: return cached value without lock
    if _stripe_publishable_key_cache:
        return StripePublishableKeyResponse(
            publishable_key=_stripe_publishable_key_cache
        )

    # Use lock to prevent concurrent S3 requests
    async with _stripe_key_lock:
        # Double-check after acquiring lock (another request may have populated cache)
        if _stripe_publishable_key_cache:
            return StripePublishableKeyResponse(
                publishable_key=_stripe_publishable_key_cache
            )

        # Check for env var override first (for local testing with pk_test_* keys)
        if STRIPE_PUBLISHABLE_KEY_OVERRIDE:
            key = STRIPE_PUBLISHABLE_KEY_OVERRIDE.strip()
            if not key.startswith("pk_"):
                raise OnyxError(
                    OnyxErrorCode.INTERNAL_ERROR,
                    "Invalid Stripe publishable key format",
                )
            _stripe_publishable_key_cache = key
            return StripePublishableKeyResponse(publishable_key=key)

        if not STRIPE_PUBLISHABLE_KEY_URL:
            raise OnyxError(
                OnyxErrorCode.INTERNAL_ERROR,
                "Stripe publishable key is not configured",
            )

        try:
            async with httpx.AsyncClient() as client:
                response = await client.get(STRIPE_PUBLISHABLE_KEY_URL)
                response.raise_for_status()
                key = response.text.strip()

                if not key.startswith("pk_"):
                    raise OnyxError(
                        OnyxErrorCode.INTERNAL_ERROR,
                        "Invalid Stripe publishable key format",
                    )

                _stripe_publishable_key_cache = key
                return StripePublishableKeyResponse(publishable_key=key)
        except httpx.HTTPError:
            raise OnyxError(
                OnyxErrorCode.INTERNAL_ERROR,
                "Failed to fetch Stripe publishable key",
            )


class ResetConnectionResponse(BaseModel):
    success: bool
    message: str


@router.post("/reset-connection")
async def reset_stripe_connection(
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
) -> ResetConnectionResponse:
    """Reset the Stripe connection circuit breaker.

    Called when user clicks "Connect to Stripe" to retry after a previous failure.
    This clears the circuit breaker flag, allowing billing requests to proceed again.
    Self-hosted only - cloud deployments don't use the circuit breaker.
    """
    if MULTI_TENANT:
        return ResetConnectionResponse(
            success=True,
            message="Circuit breaker not applicable for cloud deployments",
        )

    _close_billing_circuit()
    return ResetConnectionResponse(
        success=True,
        message="Stripe connection reset. Billing requests re-enabled.",
    )
