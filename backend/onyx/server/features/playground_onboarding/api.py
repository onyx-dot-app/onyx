"""The playground's onboarding: the workspace creator's answers and step.
Only admins reach it; the web shows the questions to the creator."""

from fastapi import APIRouter, Depends

from onyx.auth.permissions import require_permission
from onyx.db.enums import Permission
from onyx.db.models import User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.playground_onboarding.models import (
    CompanyInfo,
    OnboardingUpdate,
    PlaygroundOnboarding,
)
from onyx.server.features.playground_onboarding.store import (
    load_onboarding,
    save_company_lookup,
    update_onboarding,
)
from onyx.utils.variable_functionality import fetch_ee_implementation_or_noop

router = APIRouter(prefix="/playground/onboarding")


def _lookup_company(email: str) -> CompanyInfo | None:
    return fetch_ee_implementation_or_noop(
        "onyx.server.tenants.provisioning", "fetch_company_info", None
    )(email)


@router.get("")
def get_onboarding(
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
) -> PlaygroundOnboarding | None:
    """None when the workspace has no onboarding, such as one made before it."""
    return load_onboarding()


def _owned_record(user: User) -> PlaygroundOnboarding:
    """The record, when the caller is the workspace creator: only they answer."""
    record = load_onboarding()
    if record is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "No onboarding for this workspace")
    if record.owner_user_id != user.id:
        raise OnyxError(
            OnyxErrorCode.UNAUTHORIZED, "Only the workspace creator answers this"
        )
    return record


@router.patch("")
def patch_onboarding(
    update: OnboardingUpdate,
    user: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
) -> PlaygroundOnboarding:
    _owned_record(user)
    return update_onboarding(update)


@router.post("/company-lookup")
def lookup_company(
    user: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
) -> PlaygroundOnboarding:
    """Looks up the company behind the caller's email once; later calls return
    the stored answer."""
    record = _owned_record(user)
    if record.lookup_done:
        return record
    # Outside the record lock: the control plane can take a few seconds.
    return save_company_lookup(_lookup_company(user.email))
