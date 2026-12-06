from fastapi import APIRouter, Depends

from ee.onyx.db.user_tenant_mapping import (
    accept_user_invite,
    approve_user_invite,
    deny_user_invite,
    has_tenant_mapping,
)
from ee.onyx.server.tenants.models import (
    ApproveUserRequest,
    PendingUserSnapshot,
    RequestInviteRequest,
    TenantByDomainResponse,
)
from ee.onyx.server.tenants.provisioning import get_tenant_by_domain_from_control_plane
from ee.onyx.server.tenants.tenant_management_api import (
    FORBIDDEN_COMMON_EMAIL_SUBSTRINGS,
)
from onyx.auth.invited_users import (
    get_pending_users,
    write_pending_users,
)
from onyx.auth.permissions import require_permission
from onyx.auth.users import User
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import Permission
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.usage_limits import check_team_invites, team_admission
from onyx.utils.logger import setup_logger
from shared_configs.configs import IS_PLAYGROUND
from shared_configs.contextvars import (
    CURRENT_TENANT_ID_CONTEXTVAR,
    get_current_tenant_id,
)

logger = setup_logger()

router = APIRouter(prefix="/tenants")


def invite_self_to_tenant(email: str, tenant_id: str) -> None:
    # The pending list lives in the target tenant's KV store, not the caller's.
    token = CURRENT_TENANT_ID_CONTEXTVAR.set(tenant_id)
    try:
        pending_users = get_pending_users()
        if email in pending_users:
            return
        write_pending_users(pending_users + [email])
    finally:
        CURRENT_TENANT_ID_CONTEXTVAR.reset(token)


def _assert_tenant_is_joinable(email: str, tenant_id: str) -> None:
    """Re-derive the same-domain gate the join flow shows in the UI. Without it the
    body's tenant_id is an unchecked write into any tenant's pending list."""
    # Case-folded: the forbidden list is lower case, so GMAIL.com would pass it.
    domain = email.split("@")[-1].casefold()
    tenant: TenantByDomainResponse | None = None
    if not any(substring in domain for substring in FORBIDDEN_COMMON_EMAIL_SUBSTRINGS):
        tenant = get_tenant_by_domain_from_control_plane(
            domain, get_current_tenant_id()
        )
    if tenant is None or tenant.tenant_id != tenant_id:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "No team found for this email domain")


@router.post("/users/invite/request")
def request_invite(
    invite_request: RequestInviteRequest,
    user: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
) -> None:
    # Plain def: the control-plane lookup below blocks, so FastAPI must run
    # this route in a threadpool rather than on the event loop.
    _assert_tenant_is_joinable(user.email, invite_request.tenant_id)
    try:
        invite_self_to_tenant(user.email, invite_request.tenant_id)
    except Exception as e:
        logger.exception(
            "Failed to invite self to tenant %s: %s", invite_request.tenant_id, e
        )
        raise OnyxError(OnyxErrorCode.INTERNAL_ERROR, "Failed to request invitation")


@router.get("/users/pending")
def list_pending_users(
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
) -> list[PendingUserSnapshot]:
    pending_emails = get_pending_users()
    return [PendingUserSnapshot(email=email) for email in pending_emails]


@router.post("/users/invite/approve")
def approve_user(
    approve_user_request: ApproveUserRequest,
    user: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
) -> None:
    # Approving rewrites the catalog row for this email in every tenant, so only
    # act on an address that asked to join this one.
    email = approve_user_request.email.lower()
    if email not in {pending.lower() for pending in get_pending_users()}:
        raise OnyxError(
            OnyxErrorCode.BAD_REQUEST, "No pending join request for this email"
        )

    tenant_id = get_current_tenant_id()
    with team_admission(tenant_id):
        with get_session_with_current_tenant() as db_session:
            check_team_invites(db_session, tenant_id, user.email, [email])
        approve_user_invite(email, tenant_id)


def _check_team_place(email: str, tenant_id: str) -> None:
    """On the playground, the target team's cap for a membership the caller
    accepts. A pending invite is counted already. A membership the team no
    longer counts, such as one retired when its user joined another team,
    needs a free place. The team's users and invites live in the target
    tenant, not the caller's."""
    token = CURRENT_TENANT_ID_CONTEXTVAR.set(tenant_id)
    try:
        with get_session_with_current_tenant() as db_session:
            check_team_invites(db_session, tenant_id, email, [email])
    finally:
        CURRENT_TENANT_ID_CONTEXTVAR.reset(token)


@router.post("/users/invite/accept")
def accept_invite(
    invite_request: RequestInviteRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
) -> None:
    """
    Accept an invitation to join a tenant.
    """
    tenant_id = invite_request.tenant_id
    # On the playground only an invited caller or a member reads the target
    # team or takes its lock, so a request for another team's tenant cannot
    # tell whether that team is full, and nothing is accepted outside the lock.
    if IS_PLAYGROUND and not has_tenant_mapping(user.email, tenant_id):
        raise OnyxError(
            OnyxErrorCode.NOT_FOUND, "No invitation to this team was found."
        )
    with team_admission(tenant_id):
        if IS_PLAYGROUND:
            _check_team_place(user.email, tenant_id)
        try:
            accept_user_invite(
                user.email,
                tenant_id,
                [
                    (account.oauth_name, account.account_id)
                    for account in user.oauth_accounts
                ],
            )
        except Exception as e:
            logger.exception("Failed to accept invite: %s", str(e))
            raise OnyxError(OnyxErrorCode.INTERNAL_ERROR, "Failed to accept invitation")


@router.post("/users/invite/deny")
async def deny_invite(
    invite_request: RequestInviteRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
) -> None:
    """
    Deny an invitation to join a tenant.
    """
    try:
        deny_user_invite(user.email, invite_request.tenant_id)
    except Exception as e:
        logger.exception("Failed to deny invite: %s", str(e))
        raise OnyxError(OnyxErrorCode.INTERNAL_ERROR, "Failed to deny invitation")
