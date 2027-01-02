"""Middleware to enforce license status for SELF-HOSTED deployments only.

NOTE: This middleware is NOT used for multi-tenant (cloud) deployments.
Multi-tenant gating is handled separately by the control plane via the
/tenants/product-gating endpoint and is_tenant_gated() checks.

Scope
=====
Per-feature gating (which paths require which tier) lives in the
`tier_gate` middleware and the `PATH_PREFIX_MIN_TIER` map. This
middleware only handles the orthogonal *license-state* concerns:

  - GATED_ACCESS (fully expired) → block everything except the
    billing / auth allowlist.
  - Seat-limit-exceeded → return 402 with a structured payload so
    the FE can render the "remove users" prompt.

Per-tier feature gating is `tier_gate`'s job, regardless of deployment.

License Enforcement States
==========================
For self-hosted deployments:

1. No license (never subscribed):
   - Allow community features (basic connectors, search, chat).
   - Per-feature gating (Enterprise paths) is delegated to
     `tier_gate` — see PATH_PREFIX_MIN_TIER. This middleware does
     not block EE-only paths itself.

2. GATED_ACCESS (fully expired):
   - Block all routes except billing/auth/license.
   - User must renew subscription to continue.

3. Valid license (ACTIVE, GRACE_PERIOD, PAYMENT_REMINDER):
   - Full access to all EE features (subject to tier_gate).
   - Seat limits enforced.
   - GRACE_PERIOD / PAYMENT_REMINDER are for notifications only, not
     blocking.
"""

import logging
import time

from anyio import CapacityLimiter, to_thread
from fastapi import Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.types import ASGIApp, Receive, Scope, Send

from ee.onyx.configs.license_enforcement_config import (
    LICENSE_ENFORCEMENT_ALLOWED_PREFIXES,
)
from ee.onyx.db.license import get_cached_license_metadata, refresh_license_cache
from ee.onyx.server.license.models import LicenseMetadata
from ee.onyx.utils.license import maybe_schedule_license_reclaim
from onyx.cache.interface import CACHE_TRANSIENT_ERRORS
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.server.middleware.api_prefix import strip_api_prefix
from onyx.server.settings.models import ApplicationStatus
from shared_configs.contextvars import get_current_tenant_id


def _is_path_allowed(path: str) -> bool:
    """Check if path is in allowlist (prefix match)."""
    return any(
        path.startswith(prefix) for prefix in LICENSE_ENFORCEMENT_ALLOWED_PREFIXES
    )


# Caps the gated re-check at one DB re-check per worker per interval, since every
# request to a genuinely gated instance takes that branch, pre-auth.
_GATED_RECHECK_INTERVAL_SEC = 30.0
_last_gated_recheck = 0.0


def _refresh_from_db(tenant_id: str) -> LicenseMetadata | None:
    with get_session_with_current_tenant() as db_session:
        return refresh_license_cache(db_session, tenant_id)


# The check runs for almost every request, so it has its own threads: open streams
# can hold the whole default pool, and a slow database must not take that pool.
LICENSE_CHECK_LIMITER = CapacityLimiter(10)


def _load_license_metadata(
    tenant_id: str, logger: logging.LoggerAdapter
) -> LicenseMetadata | None:
    """Blocking cache, database and broker I/O with no socket timeout."""
    metadata = get_cached_license_metadata(tenant_id)

    # If no cached metadata, check database (cache may have been cleared)
    if not metadata:
        logger.debug("[license_enforcement] No cached license, checking database...")
        try:
            metadata = _refresh_from_db(tenant_id)
            if metadata:
                logger.info("[license_enforcement] Loaded license from database")
        except SQLAlchemyError as db_error:
            logger.warning(
                "[license_enforcement] Failed to check database for license: %s",
                db_error,
            )

    if metadata:
        # Runs before any gating decision so a gated instance heals.
        maybe_schedule_license_reclaim(metadata.expires_at, tenant_id)
    return metadata


def _should_recheck_gated() -> bool:
    global _last_gated_recheck
    now = time.monotonic()
    if now - _last_gated_recheck < _GATED_RECHECK_INTERVAL_SEC:
        return False
    _last_gated_recheck = now
    return True


def license_enforcement_middleware(
    app: ASGIApp, logger: logging.LoggerAdapter
) -> ASGIApp:
    logger.info("License enforcement middleware registered")

    async def middleware(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await app(scope, receive, send)
            return

        request = Request(scope)
        path = strip_api_prefix(request.url.path)

        if _is_path_allowed(path):
            await app(scope, receive, send)
            return

        is_gated = False
        response: JSONResponse | None = None
        tenant_id = get_current_tenant_id()

        try:
            metadata = await to_thread.run_sync(
                _load_license_metadata,
                tenant_id,
                logger,
                limiter=LICENSE_CHECK_LIMITER,
            )

            if metadata:
                if (
                    metadata.status == ApplicationStatus.GATED_ACCESS
                    and _should_recheck_gated()
                ):
                    # Re-read the row before gating: a renewal whose cache
                    # write failed must not stay gated for the entry's TTL.
                    try:
                        refreshed = await to_thread.run_sync(
                            _refresh_from_db, tenant_id, limiter=LICENSE_CHECK_LIMITER
                        )
                        if refreshed:
                            metadata = refreshed
                    except Exception as e:
                        # Best-effort: any failure keeps the cached verdict.
                        logger.warning(
                            "[license_enforcement] Gated re-check failed: %s", e
                        )

                if metadata.status == ApplicationStatus.GATED_ACCESS:
                    # GRACE_PERIOD and PAYMENT_REMINDER are notification-only,
                    # they don't block.
                    is_gated = True
                else:
                    # License is active - check seat limit
                    # used_seats in cache is kept accurate via invalidation
                    # when users are added/removed
                    if metadata.used_seats > metadata.seats:
                        logger.info(
                            "[license_enforcement] Blocking request: seat limit exceeded (%s/%s)",
                            metadata.used_seats,
                            metadata.seats,
                        )
                        response = JSONResponse(
                            status_code=402,
                            content={
                                "detail": {
                                    "error": "seat_limit_exceeded",
                                    "message": f"Seat limit exceeded: {metadata.used_seats} of {metadata.seats} seats used.",
                                    "used_seats": metadata.used_seats,
                                    "seats": metadata.seats,
                                }
                            },
                        )
            else:
                # No license in cache OR database = never subscribed.
                # Per-feature gating (which paths require Enterprise)
                # is the responsibility of the tier_gate middleware. Here we
                # just keep the request flowing — community-tier paths remain
                # accessible.
                logger.debug(
                    "[license_enforcement] No license, deferring per-feature "
                    "gating to tier_gate middleware"
                )
                is_gated = False
        except CACHE_TRANSIENT_ERRORS as e:
            logger.warning("Failed to check license metadata: %s", e)
            # Fail open - don't block users due to cache connectivity issues
            is_gated = False

        if response is not None:
            await response(scope, receive, send)
            return

        if is_gated:
            logger.info(
                "[license_enforcement] Blocking request (license expired): %s", path
            )

            response = JSONResponse(
                status_code=402,
                content={
                    "detail": {
                        "error": "license_expired",
                        "message": "Your subscription has expired. Please update your billing.",
                    }
                },
            )
            await response(scope, receive, send)
            return

        await app(scope, receive, send)

    return middleware
