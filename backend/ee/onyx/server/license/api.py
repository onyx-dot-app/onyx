"""License API endpoints for self-hosted deployments.

These endpoints allow self-hosted Onyx instances to:
1. Claim a license after Stripe checkout (via cloud data plane proxy)
2. Upload a license file manually (for air-gapped deployments)
3. View license status and seat usage
4. Refresh/delete the local license
5. Downgrade to the Community tier

NOTE: Cloud (MULTI_TENANT) deployments do NOT use these endpoints.
Cloud licensing is managed via the control plane and gated_tenants Redis key.

Every handler here is sync `def`, not `async def`, so FastAPI runs it in the
threadpool. All of the work is blocking: control-plane calls over `requests`
with a 30s timeout, sync SQLAlchemy sessions, RSA signature verification that
reads the public key off disk, and Redis. An `async def` handler runs on the
event loop and would stall every other request in the worker for the duration.
"""

import requests
from fastapi import APIRouter, Depends, File, UploadFile
from sqlalchemy.orm import Session

from ee.onyx.configs.app_configs import CLOUD_DATA_PLANE_URL
from ee.onyx.db.community_downgrade import (
    disable_paid_features__no_commit,
    make_all_cc_pairs_public__no_commit,
    remove_custom_user_groups__no_commit,
)
from ee.onyx.db.license import delete_license as db_delete_license
from ee.onyx.db.license import (
    get_license_metadata,
    refresh_license_cache,
)
from ee.onyx.personal_index.templates import delete_all_personal_index_data__no_commit
from ee.onyx.server.billing.api import invalidate_billing_info_cache
from ee.onyx.server.enterprise_settings.store import (
    reset_settings as reset_enterprise_settings,
)
from ee.onyx.server.license.models import (
    CommunityDowngradeResponse,
    LicenseResponse,
    LicenseStatusResponse,
    LicenseUploadResponse,
    SeatUsageResponse,
)
from ee.onyx.server.personal_index.deletion_check import send_connector_deletion_check
from ee.onyx.server.settings.api import is_access_gated
from ee.onyx.utils.license import (
    LicenseNotStoredError,
    LicenseRejectedError,
    claim_cooldown_is_active,
    license_from_control_plane_response,
    normalize_license_file,
    reclaim_license_from_control_plane,
    verify_and_store_license,
)
from onyx.auth.permissions import require_permission
from onyx.auth.users import User
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import Permission
from onyx.db.users import finish_user_delete
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.manage.llm.provider_cache import invalidate_provider_listing_cache
from onyx.server.settings.store import clear_chat_retention
from onyx.utils.logger import setup_logger
from shared_configs.configs import MULTI_TENANT
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

router = APIRouter(prefix="/license")


@router.get("")
def get_license_status(
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> LicenseStatusResponse:
    """Get current license status and seat usage."""
    metadata = get_license_metadata(db_session)

    if not metadata:
        return LicenseStatusResponse(has_license=False)

    return LicenseStatusResponse(
        has_license=True,
        seats=metadata.seats,
        used_seats=metadata.used_seats,
        plan_type=metadata.plan_type,
        issued_at=metadata.issued_at,
        expires_at=metadata.expires_at,
        grace_period_end=metadata.grace_period_end,
        status=metadata.status,
        expiry_warning_stage=metadata.expiry_warning_stage,
        source=metadata.source,
        trial_end=metadata.trial_end,
    )


@router.get("/seats")
def get_seat_usage(
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SeatUsageResponse:
    """Get detailed seat usage information."""
    metadata = get_license_metadata(db_session)

    if not metadata:
        return SeatUsageResponse(
            total_seats=0,
            used_seats=0,
            available_seats=0,
        )

    return SeatUsageResponse(
        total_seats=metadata.seats,
        used_seats=metadata.used_seats,
        available_seats=max(0, metadata.seats - metadata.used_seats),
    )


@router.post("/claim")
def claim_license(
    session_id: str | None = None,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> LicenseResponse:
    """Claim a license from the control plane (self-hosted only).

    With a session_id, exchanges a completed Stripe checkout for a license.
    Without one, re-claims using the stored license for auth, which picks up
    whatever the control plane regenerated after a seat or plan change.
    """
    if MULTI_TENANT:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "License claiming is only available for self-hosted deployments",
        )

    try:
        if session_id:
            response = requests.post(
                f"{CLOUD_DATA_PLANE_URL}/proxy/claim-license",
                json={"session_id": session_id},
                headers={"Content-Type": "application/json"},
                timeout=30,
            )
            response.raise_for_status()
            # A caller-supplied checkout id must not replace the license this
            # instance holds with another tenant's. Compared under the store
            # lock, which also leaves the session idle across the call above.
            payload = verify_and_store_license(
                db_session,
                license_from_control_plane_response(response),
                keep_stored_tenant=True,
            )
        else:
            if claim_cooldown_is_active():
                raise OnyxError(
                    OnyxErrorCode.RATE_LIMITED,
                    "A license sync just ran. Try again in a few seconds.",
                )
            payload = reclaim_license_from_control_plane(db_session)

        # A Stripe-side change lands with this license, so the plan snapshot
        # cached beside it is now stale.
        invalidate_billing_info_cache()

        logger.info(
            "License claimed: seats=%s, expires=%s",
            payload.seats,
            payload.expires_at.date(),
        )
        return LicenseResponse(success=True, license=payload)

    except requests.HTTPError as e:
        status_code = e.response.status_code if e.response is not None else 502
        detail = "Failed to claim license"
        try:
            error_data = e.response.json() if e.response is not None else {}
            detail = error_data.get("detail", detail)
        except Exception:
            pass
        raise OnyxError(
            OnyxErrorCode.BAD_GATEWAY, detail, status_code_override=status_code
        )
    except LicenseNotStoredError:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "No license found. Provide session_id after checkout.",
        )
    except (LicenseRejectedError, ValueError) as e:
        # A rejection is terminal: the reclaim authenticates with the blob
        # being refused, so retrying cannot help.
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, str(e))
    except requests.RequestException:
        raise OnyxError(
            OnyxErrorCode.BAD_GATEWAY, "Failed to connect to license server"
        )


@router.post("/upload")
def upload_license(
    license_file: UploadFile = File(...),
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> LicenseUploadResponse:
    """
    Upload a license file manually (self-hosted only).

    Used for air-gapped deployments where the cloud data plane is not accessible.
    The license file must be cryptographically signed by Onyx.
    """
    if MULTI_TENANT:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "License upload is only available for self-hosted deployments",
        )

    try:
        content = license_file.file.read()
        license_data = normalize_license_file(content.decode("utf-8"))
    except UnicodeDecodeError:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, "Invalid license file format")

    # The signature is the only validation needed. The license's tenant_id identifies
    # the customer in the control plane, not locally.
    try:
        payload = verify_and_store_license(db_session, license_data)
    except ValueError as e:
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, str(e))

    return LicenseUploadResponse(
        success=True,
        message=f"License uploaded successfully. {payload.seats} seats, expires {payload.expires_at.date()}",
    )


@router.post("/refresh")
def refresh_license_cache_endpoint(
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> LicenseStatusResponse:
    """
    Force refresh the license cache from the local database.

    Useful after manual database changes or to verify license validity.
    Does NOT fetch from control plane - use /claim for that.
    """
    metadata = refresh_license_cache(db_session)

    if not metadata:
        return LicenseStatusResponse(has_license=False)

    return LicenseStatusResponse(
        has_license=True,
        seats=metadata.seats,
        used_seats=metadata.used_seats,
        plan_type=metadata.plan_type,
        issued_at=metadata.issued_at,
        expires_at=metadata.expires_at,
        grace_period_end=metadata.grace_period_end,
        status=metadata.status,
        expiry_warning_stage=metadata.expiry_warning_stage,
        source=metadata.source,
        trial_end=metadata.trial_end,
    )


@router.delete("")
def delete_license(
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> dict[str, bool]:
    """
    Delete the current license.

    Admin only - removes license from database and invalidates cache.
    """
    if MULTI_TENANT:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "License deletion is only available for self-hosted deployments",
        )

    # db_delete_license invalidates after its commit and under the cache lock,
    # which is the ordering a concurrent reader needs.
    deleted = db_delete_license(db_session)

    return {"deleted": deleted}


@router.post("/downgrade")
def downgrade_to_community(
    user: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> CommunityDowngradeResponse:
    """
    Drop this deployment to the Community tier.

    Every connector becomes public, permissions synced from the sources stop
    applying, user groups are removed with what they shared made public, the
    other paid features are switched off, and the license is removed. Allowed
    only while the deployment is gated, as in the UI: a license in its grace
    period can still be renewed. Lives under /license so it stays reachable
    while an expired license gates the rest of the API.
    """
    if MULTI_TENANT:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "Downgrading is only available for self-hosted deployments",
        )
    if not is_access_gated(get_license_metadata(db_session)):
        raise OnyxError(
            OnyxErrorCode.CONFLICT,
            "Downgrading is only available while access is restricted",
        )

    # The license goes last: a failure before it leaves a licensed deployment
    # that is part way to Community, which a retry finishes.
    tenant_id = get_current_tenant_id()
    # The personal index is Enterprise only: its pairs are deleted, never
    # made public. Template and pair locks come before the membership lock.
    personal_index_deleting = delete_all_personal_index_data__no_commit(
        db_session, tenant_id
    )
    cc_pair_ids: list[int] = make_all_cc_pairs_public__no_commit(db_session)
    user_groups_removed: int = remove_custom_user_groups__no_commit(db_session)
    user_delete_cleanup = disable_paid_features__no_commit(db_session)
    db_session.commit()
    if personal_index_deleting:
        send_connector_deletion_check(tenant_id)
    finish_user_delete(user_delete_cleanup)
    # Listings are cached per group set, so a provider that just became public
    # would stay hidden from users outside its old groups until the TTL.
    invalidate_provider_listing_cache()
    reset_enterprise_settings()
    clear_chat_retention()
    db_delete_license(db_session)

    logger.notice(
        "Downgraded to Community by %s: %d connectors made public, "
        "%d user groups removed",
        user.email,
        len(cc_pair_ids),
        user_groups_removed,
    )
    return CommunityDowngradeResponse(
        connectors_made_public=len(cc_pair_ids),
        user_groups_removed=user_groups_removed,
    )
