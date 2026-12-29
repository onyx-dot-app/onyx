from uuid import UUID

from fastapi import APIRouter, Depends, Response
from fastapi_users.exceptions import UserNotExists
from sqlalchemy.orm import Session

from onyx.auth.permissions import require_permission
from onyx.auth.session_tokens import cookie_transport
from onyx.auth.users import User, UserManager, get_user_manager
from onyx.db.engine.sql_engine import get_connected_session, get_session
from onyx.db.enums import Permission, SignInMethodKind
from onyx.db.sign_in_methods import (
    delete_sso_sign_in_method__no_commit,
    fetch_sign_in_method_oauth_name,
    fetch_sso_account_ids,
    fetch_user_sign_in_method,
    fetch_user_sign_in_methods,
)
from onyx.db.sso_provider import (
    fetch_sso_providers,
    sign_in_user_id,
    user_keeps_a_way_in_without,
)
from onyx.db.users import fetch_user_by_id
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.sign_in_methods.models import (
    SignInMethodSnapshot,
)
from onyx.server.manage.sso.api import current_password_sign_in
from onyx.server.security.store import security_settings_write_lock
from onyx.utils.audit import (
    AuditAction,
    AuditOutcome,
    actor_from_user,
    emit_audit_event,
)
from onyx.utils.variable_functionality import fetch_ee_implementation_or_noop
from shared_configs.contextvars import (
    get_current_tenant_id,
    get_current_usage_credential,
)
from shared_configs.enums import UsageCredentialType

router = APIRouter(prefix="/manage/users")
user_router = APIRouter(prefix="/user/sign-in-methods")


def _list_sign_in_methods(
    db_session: Session, user_id: UUID
) -> list[SignInMethodSnapshot]:
    providers_by_id = {
        provider.id: provider for provider in fetch_sso_providers(db_session)
    }
    password_sign_in = current_password_sign_in()
    return [
        SignInMethodSnapshot.from_model(
            method,
            providers_by_id,
            keeps_a_way_in=user_keeps_a_way_in_without(
                db_session, user_id, method.id, password_sign_in=password_sign_in
            ),
            password_login_enabled=password_sign_in.enabled,
        )
        for method in fetch_user_sign_in_methods(db_session, user_id)
    ]


async def _remove_sign_in_method(
    db_session: Session,
    user_manager: UserManager,
    actor: User,
    user_id: UUID,
    method_id: int,
) -> None:
    """Take a password or an SSO provider from a user, sign out all of the
    user's sessions and revoke their personal access tokens. Refused for the
    user's last way in.

    This revokes what the user holds now. It does not block the method: a
    later sign-in through the provider, or a password reset, adds it again.
    To block a provider, turn it off or restrict its email domains."""
    user = fetch_user_by_id(db_session, user_id)
    method = fetch_user_sign_in_method(db_session, user_id, method_id)
    if user is None or method is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Sign-in method not found")
    kind = method.kind
    provider_name = fetch_sign_in_method_oauth_name(db_session, method)
    if not kind.is_held_by_the_user():
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "This sign-in method is a workspace setting. Only that setting "
            "takes it away, for all users.",
        )

    def refuse_the_last_way_in() -> None:
        if not user_keeps_a_way_in_without(
            db_session,
            user_id,
            method_id,
            password_sign_in=current_password_sign_in(),
        ):
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "This is the last way to sign in to the account. It cannot be removed.",
            )

    refuse_the_last_way_in()
    try:
        if kind == SignInMethodKind.PASSWORD:
            await user_manager.remove_password(user_id)
        elif provider_name is not None:
            # Revoke first, so a failure leaves the method there for a retry.
            await user_manager.revoke_access(user_id)
            # The lock keeps a provider or password login from going off
            # between the check and the removal. It is not held across an
            # await.
            with security_settings_write_lock():
                refuse_the_last_way_in()
                # Nothing commits until the catalog is clean.
                fetch_ee_implementation_or_noop(
                    "onyx.db.user_tenant_mapping", "forget_user_oauth_identities", None
                )(
                    get_current_tenant_id(),
                    provider_name,
                    fetch_sso_account_ids(db_session, user_id, provider_name),
                )
                delete_sso_sign_in_method__no_commit(
                    db_session, user_id, method_id, provider_name
                )
                db_session.commit()
            # A sign-in between the two steps made a session, which can
            # make a token.
            await user_manager.revoke_access(user_id)
    except UserNotExists:
        raise OnyxError(OnyxErrorCode.USER_NOT_FOUND, "User not found")

    emit_audit_event(
        AuditAction.USER_SIGN_IN_METHOD_REMOVE,
        AuditOutcome.SUCCESS,
        actor=actor_from_user(actor),
        resource_type="user",
        resource_id=str(user_id),
        extra={"kind": kind.value, "provider_name": provider_name},
    )


@router.get("/{user_id}/sign-in-methods")
def list_user_sign_in_methods(
    user_id: UUID,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> list[SignInMethodSnapshot]:
    """The ways that a user signed in: a password that the user knows, each
    SSO provider, an emailed link and a JWT."""
    if fetch_user_by_id(db_session, user_id) is None:
        raise OnyxError(OnyxErrorCode.USER_NOT_FOUND, "User not found")
    return _list_sign_in_methods(db_session, user_id)


@router.delete("/{user_id}/sign-in-methods/{method_id}")
async def remove_user_sign_in_method(
    user_id: UUID,
    method_id: int,
    admin_user: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    user_manager: UserManager = Depends(get_user_manager),
    db_session: Session = Depends(get_connected_session),
) -> None:
    """Take a password or an SSO provider from a user. See
    _remove_sign_in_method. To take all access away, deactivate the user."""
    await _remove_sign_in_method(
        db_session, user_manager, admin_user, user_id, method_id
    )


@user_router.get("")
def list_my_sign_in_methods(
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> list[SignInMethodSnapshot]:
    """The ways that the current user signed in."""
    user_id = sign_in_user_id(user)
    if user_id is None:
        return []
    return _list_sign_in_methods(db_session, user_id)


@user_router.delete("/{method_id}")
async def remove_my_sign_in_method(
    method_id: int,
    response: Response,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    user_manager: UserManager = Depends(get_user_manager),
    db_session: Session = Depends(get_connected_session),
) -> None:
    """Take a password or an SSO provider from the current user. See
    _remove_sign_in_method. The session that makes the request is also signed
    out, so a stolen session cannot keep itself and end the others: the user
    signs in again through a method that is left."""
    credential = get_current_usage_credential()
    if credential is None or credential.credential_type != UsageCredentialType.SESSION:
        # A token is not the user at the keyboard.
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "Sign in on the web to remove a sign-in method.",
        )
    user_id = sign_in_user_id(user)
    if user_id is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Sign-in method not found")
    await _remove_sign_in_method(db_session, user_manager, user, user_id, method_id)
    # A JWT session cannot be revoked on the server. Without its cookie, the
    # browser that made the request is signed out on every session backend.
    response.delete_cookie(
        cookie_transport.cookie_name,
        path=cookie_transport.cookie_path,
        domain=cookie_transport.cookie_domain,
        secure=cookie_transport.cookie_secure,
        httponly=cookie_transport.cookie_httponly,
        samesite=cookie_transport.cookie_samesite,
    )
