import asyncio
import hashlib
import os
import secrets
import string
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator, Sequence
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timedelta, timezone
from functools import partial
from typing import (
    Any,
    Dict,
    List,
    Literal,
    NamedTuple,
    Optional,
    Protocol,
    Tuple,
    TypeVar,
    cast,
)
from urllib.parse import unquote, urlparse

import jwt
from email_validator import EmailNotValidError, EmailUndeliverableError, validate_email
from fastapi import (
    APIRouter,
    Depends,
    Query,
    Request,
    Response,
    WebSocket,
    WebSocketException,
    status,
)
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.routing import APIRoute
from fastapi.security import OAuth2PasswordRequestForm
from fastapi_users import (
    BaseUserManager,
    FastAPIUsers,
    UUIDIDMixin,
    exceptions,
    models,
    schemas,
)
from fastapi_users.authentication import (
    AuthenticationBackend,
    BearerTransport,
    JWTStrategy,
    RedisStrategy,  # ty: ignore[possibly-missing-import]
    Strategy,
)
from fastapi_users.authentication.strategy.db import (
    AccessTokenDatabase,
    DatabaseStrategy,
)
from fastapi_users.exceptions import UserAlreadyExists
from fastapi_users.jwt import SecretType, decode_jwt, generate_jwt
from fastapi_users.manager import UserManagerDependency
from fastapi_users.openapi import OpenAPIResponseType
from fastapi_users.router.common import ErrorCode, ErrorModel
from fastapi_users_db_sqlalchemy import SQLAlchemyUserDatabase
from fastapi_users_db_sqlalchemy.access_token import SQLAlchemyAccessTokenDatabase
from httpx_oauth.exceptions import GetIdEmailError
from httpx_oauth.integrations.fastapi import (
    OAuth2AuthorizeCallback,
    OAuth2AuthorizeCallbackError,
)
from httpx_oauth.oauth2 import BaseOAuth2, GetAccessTokenError, OAuth2Token
from pydantic import BaseModel

# no-direct-redis: allow session store for AUTH_BACKEND=redis
from redis.exceptions import WatchError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session
from starlette.routing import BaseRoute

from onyx.auth.api_key import get_hashed_api_key_from_request
from onyx.auth.disposable_email_validator import is_disposable_email
from onyx.auth.email_utils import (
    send_forgot_password_email,
    send_user_verification_email,
)
from onyx.auth.invited_users import get_invited_users, remove_user_from_invited_users
from onyx.auth.jwt import verify_jwt_token
from onyx.auth.login_claims_capture import capture_oauth_login_claims
from onyx.auth.magic_link import MAGIC_LINK_USE_SSO_CODE
from onyx.auth.mobile_sso.sso_completion import (
    apply_mobile_state,
    complete_mobile_sso,
    is_mobile_sso,
)
from onyx.auth.oidc_client import (
    is_authorization_code_rejected,
    log_token_exchange_failure,
)
from onyx.auth.pat import get_hashed_pat_from_request
from onyx.auth.permissions import get_effective_permissions, has_global_permission
from onyx.auth.pkce import generate_pkce_pair
from onyx.auth.schemas import UserCreate
from onyx.auth.session_tokens import (
    SESSION_TOKEN_GRACE_PERIOD_SECONDS,
    SessionRejection,
    build_session_rejection_error,
    build_session_token_value,
    build_session_tombstone_value,
    classify_session_token_value,
    clear_unrecognized_session_cookie,
    compute_session_expires_at,
    cookie_transport,
    may_be_session_token,
    physical_session_ttl_seconds,
    record_session_rejection,
)
from onyx.auth.signup_rate_limit import enforce_signup_rate_limit
from onyx.browser_extension.tokens import redeem_extension_token
from onyx.configs.app_configs import (
    AUTH_BACKEND,
    AUTH_COOKIE_EXPIRE_TIME_SECONDS,
    DEV_MODE,
    EMAIL_CONFIGURED,
    INTEGRATION_TESTS_MODE,
    REDIS_AUTH_KEY_PREFIX,
    REDIS_USER_SESSIONS_KEY_PREFIX,
    REQUIRE_EMAIL_VERIFICATION,
    SESSION_EXPIRE_TIME_SECONDS,
    USER_AUTH_SECRET,
    WEB_DOMAIN,
)
from onyx.configs.constants import (
    ANONYMOUS_USER_COOKIE_NAME,
    ANONYMOUS_USER_EMAIL,
    ANONYMOUS_USER_UUID,
    DANSWER_API_KEY_PREFIX,
    FASTAPI_USERS_AUTH_COOKIE_NAME,
    PASSWORD_SPECIAL_CHARS,
    SIGNUP_CODE_COOKIE_NAME,
    UNNAMED_KEY_PLACEHOLDER,
    AuthBackend,
    MilestoneRecordType,
    OnyxRedisLocks,
)
from onyx.db.api_key import fetch_api_key_auth_result
from onyx.db.api_key_email import is_api_key_email_address
from onyx.db.auth import (
    delete_access_tokens_for_user,
    get_access_token_db,
    get_auth_session,
    get_default_admin_user_emails,
    get_user_count,
    get_user_db,
    lock_user_for_password_change,
)
from onyx.db.engine.async_sql_engine import get_async_session_context_manager
from onyx.db.engine.sql_engine import (
    get_session_with_current_tenant,
    get_session_with_tenant,
)
from onyx.db.engine.tenant_utils import is_workspace_id, tenant_schema_exists
from onyx.db.enums import AccountType, Permission, SignInMethodKind
from onyx.db.models import AccessToken, OAuthAccount, User
from onyx.db.pat import resolve_pat, revoke_all_pats_for_user__no_commit
from onyx.db.permissions import lock_group_membership
from onyx.db.pinned_personas import seed_pinned_personas_from_featured
from onyx.db.sandbox import (
    get_sandbox_purge_targets,
    get_user_sandbox_blob_prefixes,
)
from onyx.db.sign_in_methods import (
    record_password_sign_in,
    record_sign_in_method,
    record_sign_in_method__no_commit,
    set_password_sign_in__no_commit,
)
from onyx.db.sso_provider import email_domain_is_allowed, lock_sso_provider_for_share
from onyx.db.users import (
    admin_exists,
    assign_user_to_default_groups__no_commit,
    delete_user_from_db__no_commit,
    fetch_user_by_id,
    finish_user_delete,
    get_user_by_email,
    get_user_by_oauth_account,
    get_user_from_async_session,
    grant_admin_to_verified_user__no_commit,
    is_limited_user,
    promote_placeholder_to_web_login__no_commit,
    reconcile_user_email__no_commit,
    user_is_admin,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import (
    OnyxError,
    log_onyx_error,
    onyx_error_to_json_response,
)
from onyx.oauth_provider.auth import (
    authenticate_oauth_provider_request,
    extract_oauth_provider_bearer,
)
from onyx.redis.redis_pool import (
    # no-direct-redis: allow session store for AUTH_BACKEND=redis
    get_async_redis_connection,
    retrieve_auth_token_data,
    retrieve_ws_token_data,
)
from onyx.server.features.playground_onboarding.store import seed_onboarding
from onyx.server.features.sandbox.firecracker.purge import (
    purge_harness_sandboxes,
)
from onyx.server.features.sandbox.snapshot_manager import (
    delete_sandbox_blobs_best_effort,
)
from onyx.server.playground import (
    PlaygroundRestrictedFeature,
    is_restricted_in_playground,
)
from onyx.server.security.store import (
    apply_default_password_lockdown,
    get_security_settings,
)
from onyx.server.settings.store import load_settings
from onyx.server.utils import BasicAuthenticationError
from onyx.utils.audit import (
    AuditAction,
    AuditActor,
    AuditOutcome,
    actor_from_user,
    emit_audit_event,
)
from onyx.utils.fleet_telemetry import (
    LoginFailure,
    count_failure,
    count_login_failures,
)
from onyx.utils.logger import setup_logger
from onyx.utils.telemetry import (
    mt_cloud_identify_user,
    mt_cloud_telemetry,
)
from onyx.utils.timing import log_function_time
from onyx.utils.url import add_url_params, sanitize_next_url
from onyx.utils.variable_functionality import fetch_ee_implementation_or_noop
from shared_configs.configs import (
    IS_PLAYGROUND,
    MULTI_TENANT,
    POSTGRES_DEFAULT_SCHEMA,
    async_return_default_schema,
)
from shared_configs.contextvars import (
    CURRENT_TENANT_ID_CONTEXTVAR,
    CURRENT_USAGE_CREDENTIAL_CONTEXTVAR,
    CURRENT_USER_ID_CONTEXTVAR,
    SESSION_TENANT_OVERRIDE_CONTEXTVAR,
    UsageCredentialIdentity,
    get_current_tenant_id,
    get_optional_tenant_id,
)
from shared_configs.enums import UsageCredentialType

logger = setup_logger()

REGISTER_INVITE_ONLY_CODE = "REGISTER_INVITE_ONLY"


def is_user_admin(user: User) -> bool:
    return has_global_permission(user, Permission.FULL_ADMIN_PANEL_ACCESS)


def verify_auth_setting() -> None:
    """Warn operators about inert AUTH_TYPE env values so they get cleaned up.
    Call at app startup only, not from migrations/scripts."""
    raw_auth_type = (os.environ.get("AUTH_TYPE") or "").lower()

    if raw_auth_type == "disabled":
        logger.warning(
            "AUTH_TYPE='disabled' is no longer supported. Authentication is "
            "always enabled. Remove the env var."
        )
    if raw_auth_type in ("google_oauth", "oidc", "saml"):
        logger.warning(
            "AUTH_TYPE='%s' single-provider mode was removed and Onyx is running "
            "as 'basic'. SSO login is now served by SSO provider rows (Admin "
            "Panel > Organization > SSO Providers). Remove AUTH_TYPE and the "
            "legacy SSO env vars.",
            raw_auth_type,
        )

    logger.notice("Using Auth Type: %s", "cloud" if MULTI_TENANT else "basic")


def verify_user_auth_secret() -> None:
    """Refuse to start a real deployment without a USER_AUTH_SECRET.

    The secret signs password-reset and email-verification tokens, OAuth login
    state, and captcha cookies. An empty value makes all of them forgeable, so a
    production deployment must provide one. DEV_MODE / INTEGRATION_TESTS_MODE
    downgrade this to a warning so local and CI environments keep working.

    This only runs on app startup, not during migrations/scripts.
    """
    if USER_AUTH_SECRET.strip():
        return

    message = (
        "USER_AUTH_SECRET is empty. It signs password-reset and email-"
        "verification tokens, OAuth login state, and captcha cookies, so an "
        "empty value lets attackers forge them. Generate one with "
        "`openssl rand -hex 32` and set USER_AUTH_SECRET."
    )
    if DEV_MODE or INTEGRATION_TESTS_MODE:
        logger.warning(
            "%s Allowed because DEV_MODE/INTEGRATION_TESTS_MODE is set.", message
        )
        return

    raise ValueError(message)


def get_display_email(email: str | None, space_less: bool = False) -> str:
    if email and is_api_key_email_address(email):
        name = email.split("@")[0]
        if name == DANSWER_API_KEY_PREFIX + UNNAMED_KEY_PLACEHOLDER:
            return "Unnamed API Key"

        if space_less:
            return name

        return name.replace("API_KEY__", "API Key: ")

    return email or ""


_GENERATED_PASSWORD_DEFAULT_LENGTH = 12


def generate_password() -> str:
    """Random password that satisfies the configured password policy, so
    `validate_password` accepts it (admin reset, JWT user provisioning)."""
    settings = get_security_settings()
    length = min(
        max(_GENERATED_PASSWORD_DEFAULT_LENGTH, settings.password_min_length),
        settings.password_max_length,
    )
    # One of each class satisfies every require_* flag. The policy floors
    # password_max_length at 4, so all four always fit. Specials come only from
    # PASSWORD_SPECIAL_CHARS, the set validate_password accepts.
    character_classes = (
        string.ascii_lowercase,
        string.ascii_uppercase,
        string.digits,
        PASSWORD_SPECIAL_CHARS,
    )
    password = [secrets.choice(chars) for chars in character_classes]
    all_characters = "".join(character_classes)
    password.extend(
        secrets.choice(all_characters) for _ in range(length - len(password))
    )
    secrets.SystemRandom().shuffle(password)
    return "".join(password)


# Single-tenant with REQUIRE_EMAIL_VERIFICATION: an account becomes an admin
# only after it proves its email address (see on_after_verify), so a
# registrant cannot claim the first admin with an address they do not own.
ADMIN_WAITS_FOR_VERIFICATION = not MULTI_TENANT and REQUIRE_EMAIL_VERIFICATION

VERIFY_WRONG_PASSWORD_CODE = "VERIFY_USER_WRONG_PASSWORD"


def _assign_default_groups__no_commit(
    db_session: Session, user: User, *, is_first_user: bool
) -> bool:
    """Put a new web-login user in the Admin or Basic default group. Returns
    whether they got admin."""
    is_default_admin = user.email in get_default_admin_user_emails()
    if user.is_verified and ADMIN_WAITS_FOR_VERIFICATION:
        # The user count also holds unverified registrants, so it cannot tell
        # whether a verified admin exists.
        if grant_admin_to_verified_user__no_commit(
            db_session, user, is_default_admin=is_default_admin
        ):
            return True
        assign_user_to_default_groups__no_commit(db_session, user, is_admin=False)
        return False
    # The caller counted the users before this transaction, so another sign-up
    # can have become the first admin since. Check again under the lock.
    lock_group_membership(db_session)
    is_admin = (
        is_first_user
        and not ADMIN_WAITS_FOR_VERIFICATION
        and not admin_exists(db_session, other_than=user.id)
    ) or (user.is_verified and is_default_admin)
    assign_user_to_default_groups__no_commit(db_session, user, is_admin=is_admin)
    return is_admin


def _assign_default_groups(user: User, *, is_first_user: bool) -> bool:
    with get_session_with_current_tenant() as db_session:
        is_admin = _assign_default_groups__no_commit(
            db_session, user, is_first_user=is_first_user
        )
        db_session.commit()
    return is_admin


def _grant_verified_admin(
    user_id: uuid.UUID,
    *,
    is_default_admin: bool,
    source: str,
    first_admin_only: bool = False,
) -> bool:
    """Add a verified web-login user to the Admin group if
    grant_admin_to_verified_user__no_commit allows it, and record the grant."""
    with get_session_with_current_tenant() as db_session:
        db_user = fetch_user_by_id(db_session, user_id)
        if (
            db_user is None
            or not db_user.is_verified
            or db_user.account_type != AccountType.STANDARD
            or user_is_admin(db_user)
        ):
            return False
        # Grant only: the account already has its groups, and an admin may
        # have changed them.
        granted = grant_admin_to_verified_user__no_commit(
            db_session,
            db_user,
            is_default_admin=is_default_admin,
            first_admin_only=first_admin_only,
        )
        db_session.commit()
        email = db_user.email
    if not granted:
        return False
    logger.notice("Granted admin access to user %s (%s)", user_id, source)
    # This grant skips the admin-access route, so record it here.
    emit_audit_event(
        AuditAction.USER_ROLE_CHANGE,
        AuditOutcome.SUCCESS,
        actor=AuditActor(user_id=str(user_id), email=email),
        resource_type="user",
        resource_id=str(user_id),
        extra={"target_email": email, "is_admin": True, "source": source},
    )
    return True


def grant_first_admin_if_missing(user: User) -> bool:
    """Retry a first-admin grant that verification did not commit, for
    example after a lock timeout. With verification required, a verified user
    gets admin at login only while no account holds admin access. A
    deactivated or unverified admin still counts, so this cannot pick a new
    admin after setup is complete."""
    if (
        not ADMIN_WAITS_FOR_VERIFICATION
        or not user.is_verified
        or user.account_type != AccountType.STANDARD
        or user_is_admin(user)
    ):
        return False
    try:
        with get_session_with_current_tenant() as db_session:
            if admin_exists(db_session, other_than=user.id):
                return False
        return _grant_verified_admin(
            user.id,
            is_default_admin=False,
            source="no_admin",
            first_admin_only=True,
        )
    except Exception:
        # The next login tries again.
        logger.exception("Could not grant the first admin to user %s", user.id)
        return False


def _verify_email_domain_strict(email: str) -> None:
    """Check the allowed email domains before an address counts as verified.
    The setting can change after registration. Reads the settings strictly:
    the fallback defaults usually allow every domain."""
    try:
        security_settings = get_security_settings(allow_fallback=False)
    except Exception as e:
        logger.exception("Could not read the security settings")
        raise OnyxError(
            OnyxErrorCode.SERVICE_UNAVAILABLE,
            "Could not check the sign-in settings. Try again in a moment.",
        ) from e
    verify_email_domain(
        email, valid_email_domains=security_settings.valid_email_domains
    )


def email_passes_workspace_domains(email: str) -> bool:
    """True when the workspace email domain list allows ``email``, or when the
    list is empty. Reads the settings strictly: the fallback defaults usually
    allow every domain."""
    try:
        security_settings = get_security_settings(allow_fallback=False)
    except Exception as e:
        logger.exception("Could not read the security settings")
        raise OnyxError(
            OnyxErrorCode.SERVICE_UNAVAILABLE,
            "Could not check the sign-in settings. Try again in a moment.",
        ) from e
    return email_domain_is_allowed(email, security_settings.valid_email_domains)


def user_needs_to_be_verified() -> bool:
    # SSO-provisioned users are created is_verified, so this only ever bites
    # password signups.
    return REQUIRE_EMAIL_VERIFICATION


def anonymous_user_enabled(*, tenant_id: str | None) -> bool:
    from onyx.cache.factory import get_cache_backend

    # Restricted on the playground, whatever the cache says.
    if is_restricted_in_playground(PlaygroundRestrictedFeature.ANONYMOUS_ACCESS):
        return False

    if tenant_id is None:
        return False
    cache = get_cache_backend(tenant_id=tenant_id)
    value = cache.get(OnyxRedisLocks.ANONYMOUS_USER_ENABLED)

    if value is None:
        return False

    return int(value.decode("utf-8")) == 1


def workspace_invite_only_enabled() -> bool:
    try:
        settings = load_settings(raise_on_error=True)
    except Exception:
        # Fail closed: if the setting can't be read, treat the workspace as
        # invite-only rather than silently admitting uninvited users.
        logger.error("Could not load invite-only setting; failing closed (invite-only)")
        return True
    return settings.invite_only_enabled


def verify_email_is_invited(email: str) -> None:
    if not workspace_invite_only_enabled():
        return

    whitelist = get_invited_users()

    if not email:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, "Email must be specified")

    try:
        email_info = validate_email(email, check_deliverability=False)
    except EmailUndeliverableError:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, "Email is not valid")

    for email_whitelist in whitelist:
        try:
            # normalized emails are now being inserted into the db
            # we can remove this normalization on read after some time has passed
            email_info_whitelist = validate_email(
                email_whitelist, check_deliverability=False
            )
        except EmailNotValidError:
            continue

        # oddly, normalization does not include lowercasing the user part of the
        # email address ... which we want to allow
        if email_info.normalized.lower() == email_info_whitelist.normalized.lower():
            return

    raise OnyxError(
        OnyxErrorCode.UNAUTHORIZED,
        "This workspace is invite-only. Please ask your admin to invite you.",
    )


def remove_user_from_invited_users_after_login(
    email: str, user_id: uuid.UUID, tenant_id: str
) -> None:
    """Best-effort invite cleanup. A leftover entry is inert once the user is a
    member, so a failure must not fail the login."""
    try:
        remove_user_from_invited_users(email)
    except Exception:
        logger.warning(
            "Invite cleanup failed after login: user_id=%s tenant=%s",
            user_id,
            tenant_id,
            exc_info=True,
        )


def rekey_tenant_mapping_after_login(
    email: str,
    tenant_id: str,
    oauth_identities: list[tuple[str, str]],
    previous_email: str | None = None,
) -> None:
    """Best-effort catalog rekey for a login that has already succeeded.

    Tenant resolution routes by linked subject, so a membership row left under
    the old address still reaches the right workspace and the next login retries.
    """
    try:
        fetch_ee_implementation_or_noop(
            "onyx.db.user_tenant_mapping", "rekey_user_mapping_email", None
        )(email, tenant_id, oauth_identities, previous_email)
    except Exception:
        logger.warning(
            "Tenant mapping rekey failed after login: tenant=%s",
            tenant_id,
            exc_info=True,
        )


def verify_email_in_whitelist(
    email: str,
    tenant_id: str,
    oauth_name: str | None = None,
    account_id: str | None = None,
) -> None:
    with get_session_with_tenant(tenant_id=tenant_id) as db_session:
        user = get_user_by_email(email, db_session)
        if user is None and oauth_name and account_id:
            # A linked subject proves this is an existing member even when the
            # provider has renamed their address since the previous login.
            user = get_user_by_oauth_account(oauth_name, account_id, db_session)
        # A permission-sync placeholder is not a member: appearing in a
        # connector's ACLs must not satisfy invite-only, so the invite check
        # applies until the person actually joins.
        if user is None or not user.account_type.is_web_login():
            verify_email_is_invited(email)


def verify_email_domain(
    email: str,
    *,
    valid_email_domains: Sequence[str],
    is_registration: bool = False,
) -> None:
    if email.count("@") != 1:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, "Email is not valid")

    local_part, domain = email.split("@")
    domain = domain.lower()
    local_part = local_part.lower()

    if MULTI_TENANT:
        # Reject googlemail.com so gmail.com is the single canonical form
        # (they deliver to the same inbox).
        if domain == "googlemail.com":
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "Please use @gmail.com instead of @googlemail.com.",
            )

        # Only block dotted Gmail on new signups — existing users must still be
        # able to sign in with the address they originally registered with.
        if is_registration and domain == "gmail.com" and "." in local_part:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "Gmail addresses with '.' are not allowed. Please use your base email address.",
            )

        if "+" in local_part and domain != "onyx.app":
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "Email addresses with '+' are not allowed. Please use your base email address.",
            )

    # Check if email uses a disposable/temporary domain
    if is_disposable_email(email):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Disposable email addresses are not allowed. Please use a permanent email address.",
        )

    # Check domain whitelist if configured
    if valid_email_domains:
        if domain not in valid_email_domains:
            raise OnyxError(OnyxErrorCode.INVALID_INPUT, "Email domain is not valid")


def enforce_seat_limit(
    db_session: Session,
    seats_needed: int = 1,
    reactivated_email: str | None = None,
) -> None:
    """Raise ``OnyxError(SEAT_LIMIT_EXCEEDED)`` if seats would be exceeded.

    Self-hosted runs ``check_seat_availability``. Use
    ``enforce_seat_limit_locked`` when followed by a write in the same
    transaction.

    Cloud bills the seat through Stripe, and takes the seat lock itself. The
    write either adds a user, or makes a deactivated one active: name that
    one with ``reactivated_email``. An invitation holds no seat, so the new
    user of an invited person is billed here.
    """
    if MULTI_TENANT:
        tenant_id = get_current_tenant_id()
        if reactivated_email is None:
            fetch_ee_implementation_or_noop(
                "onyx.server.tenants.billing",
                "bill_new_user_seat",
                lambda **_kw: None,
            )(db_session=db_session, tenant_id=tenant_id)
            return
        fetch_ee_implementation_or_noop(
            "onyx.server.tenants.billing",
            "bill_reactivated_seat",
            lambda **_kw: None,
        )(db_session=db_session, tenant_id=tenant_id, email=reactivated_email)
        return

    result = fetch_ee_implementation_or_noop(
        "onyx.db.license", "check_seat_availability", None
    )(db_session, seats_needed=seats_needed)
    if result is not None and not result.available:
        raise OnyxError(OnyxErrorCode.SEAT_LIMIT_EXCEEDED, result.error_message)


def enforce_seat_limit_locked(
    db_session: Session,
    seats_needed: int = 1,
    reactivated_email: str | None = None,
) -> None:
    """Take the tenant's seat lock, then enforce. The lock is held until
    ``db_session``'s transaction ends, so the seat-consuming write that
    follows (e.g. ``activate_user``) is covered.

    Self-hosted: the lock is on ``db_session``.

    Cloud: the billing takes it on the catalog database, where invites and
    SCIM take it. The tenant's own database can be another one, and a lock
    there would not exclude them.
    """
    if not MULTI_TENANT:
        fetch_ee_implementation_or_noop("onyx.db.license", "acquire_seat_lock", None)(
            db_session, get_current_tenant_id()
        )

    enforce_seat_limit(
        db_session, seats_needed=seats_needed, reactivated_email=reactivated_email
    )


async def _take_new_user_seat(session: AsyncSession) -> None:
    """Take the seat of the user that ``session`` is about to add, and hold
    the seat lock until its transaction ends.

    Cloud waits for the seat lock and for Stripe on blocking connections, so
    it runs in a thread. On the event loop, a second sign-up that waits for
    the lock would stall the first one, which holds it until its commit.
    """
    if not MULTI_TENANT:
        await session.run_sync(lambda s: enforce_seat_limit_locked(s, seats_needed=1))
        return
    # The lock is released when this transaction ends. Begin it here, so the
    # thread finds it open and does no I/O on the session.
    await session.connection()
    await asyncio.to_thread(enforce_seat_limit_locked, session.sync_session)


def _user_currently_counts_toward_seats(user: User) -> bool:
    """Delegate to canonical ``ee/onyx/db/license.py:user_counts_toward_seats``."""
    return bool(
        fetch_ee_implementation_or_noop(
            "onyx.db.license", "user_counts_toward_seats", False
        )(user)
    )


def _upgrade_will_add_seat(user_before: User, will_become_active: bool) -> bool:
    """Whether promoting to STANDARD will consume a seat.

    Cloud counts active users with a membership row, not user attributes, so
    a promotion is seat-neutral here. Self-hosted compares the per-user
    predicate before vs after.
    """
    if MULTI_TENANT:
        return False
    will_be_counted = will_become_active and user_before.email != ANONYMOUS_USER_EMAIL
    return will_be_counted and not _user_currently_counts_toward_seats(user_before)


def _invalidate_license_cache_after_seat_change() -> None:
    """Invalidate license cache so middleware re-reads ``used_seats``."""
    fetch_ee_implementation_or_noop(
        "onyx.db.license", "invalidate_license_cache", None
    )()


def _upgrade_placeholder_to_web_login__no_commit(
    user_id: uuid.UUID, is_verified_by_default: bool, db_session: Session
) -> bool:
    """Promote a placeholder row (EXT_PERM_USER, BOT) to a real web login.

    Does NOT commit. Must run on the session that already holds the ``"user"``
    row lock from ``reconcile_user_email__no_commit``; a second connection
    would wait on that lock until the callback returns, which it never does.

    Locks the row again rather than trusting that one: an email change commits
    the reconcile before this runs, which drops it. Re-locking on the same
    connection is a no-op when it is still held, and serializes concurrent
    first logins when it is not.

    Returns whether the upgrade consumed a seat.
    """
    user = fetch_user_by_id(db_session, user_id, for_update=True)
    if user is None:
        return False

    # The caller decided to promote from a read taken before this lock. Confirm
    # the row is still a placeholder now that it is held: a concurrent login may
    # have promoted it already, and an admin may have since deactivated the
    # resulting account. Promoting again would reactivate a disabled account and
    # re-check a seat that is already taken.
    if user.account_type.is_web_login():
        return False

    # The row is active once this returns: it already was, or the promotion
    # below reactivates it.
    seat_added = False
    if _upgrade_will_add_seat(user, will_become_active=True):
        enforce_seat_limit_locked(db_session, seats_needed=1)
        seat_added = True

    promote_placeholder_to_web_login__no_commit(
        db_session, user, is_verified=is_verified_by_default
    )
    return seat_added


def signup_code_from_request(request: Request | None) -> str | None:
    """The code from a Cloud sign-up link, which the web keeps in a cookie.

    Next percent-encodes a cookie value and Starlette does not decode it.
    """
    code = request.cookies.get(SIGNUP_CODE_COOKIE_NAME) if request else None
    return unquote(code) if code else None


async def resolve_tenant_for_user(email: str, request: Request | None = None) -> str:
    """Workspace to bind a user to. An explicit override wins, since an SSO login
    knows its workspace before the user row exists."""
    override = SESSION_TENANT_OVERRIDE_CONTEXTVAR.get()
    if override is not None:
        return override

    return await fetch_ee_implementation_or_noop(
        "onyx.server.tenants.provisioning",
        "get_or_provision_tenant",
        async_return_default_schema,
    )(email=email, request=request)


def _tenant_for_email(email: str) -> str:
    return fetch_ee_implementation_or_noop(
        "onyx.db.user_tenant_mapping",
        "get_tenant_id_for_email",
        POSTGRES_DEFAULT_SCHEMA,
    )(email)


@contextmanager
def _user_workspace(tenant_id: str | None) -> Iterator[None]:
    token = CURRENT_TENANT_ID_CONTEXTVAR.set(tenant_id)
    try:
        yield
    finally:
        CURRENT_TENANT_ID_CONTEXTVAR.reset(token)


class _AuthenticatedLogin(NamedTuple):
    user: User
    tenant_id: str
    oauth_subject: tuple[str, str] | None = None


class UserManager(UUIDIDMixin, BaseUserManager[User, uuid.UUID]):
    reset_password_token_secret = USER_AUTH_SECRET
    verification_token_secret = USER_AUTH_SECRET
    verification_token_lifetime_seconds = AUTH_COOKIE_EXPIRE_TIME_SECONDS
    user_db: SQLAlchemyUserDatabase[User, uuid.UUID]

    # FastAPI shares this manager across the login route and its session strategy.
    # The active email mapping can change while the request is in progress.
    _login: _AuthenticatedLogin | None = None

    async def _login_for_user(self, user: User) -> _AuthenticatedLogin:
        if self._login is None or self._login.user is not user:
            self._login = _AuthenticatedLogin(
                user, await resolve_tenant_for_user(user.email)
            )
        return self._login

    async def session_tenant(self, user: User) -> str:
        login = await self._login_for_user(user)
        if MULTI_TENANT:
            check = fetch_ee_implementation_or_noop(
                "onyx.db.user_tenant_mapping", "is_active_member", False
            )
            is_member = await asyncio.to_thread(
                check, login.tenant_id, user.email, login.oauth_subject
            )
            if not is_member:
                # The sign-in is the acceptance of a sole pending invitation.
                # It can bill a seat, so it waits for the credential check
                # that every caller has passed by now.
                is_member = await asyncio.to_thread(
                    fetch_ee_implementation_or_noop(
                        "onyx.db.user_tenant_mapping", "accept_sole_invitation", False
                    ),
                    user.email,
                    login.tenant_id,
                )
            if not is_member:
                raise OnyxError(
                    OnyxErrorCode.UNAUTHENTICATED, "Workspace membership changed."
                )
        return login.tenant_id

    async def delete(
        self,
        user: User,
        request: Request | None = None,
    ) -> None:
        await self.on_before_delete(user, request)
        sandbox_blob_prefixes = await self.user_db.session.run_sync(
            partial(get_user_sandbox_blob_prefixes, user_id=user.id)
        )
        purge_targets = await self.user_db.session.run_sync(
            partial(get_sandbox_purge_targets, user_id=user.id)
        )
        cleanup = await self.user_db.session.run_sync(
            partial(delete_user_from_db__no_commit, user)
        )
        await self.user_db.session.commit()
        await asyncio.to_thread(finish_user_delete, cleanup)
        await asyncio.to_thread(delete_sandbox_blobs_best_effort, sandbox_blob_prefixes)
        await asyncio.to_thread(purge_harness_sandboxes, purge_targets)
        await self.on_after_delete(user, request)

    @asynccontextmanager
    async def _tenant_session_with_bound_user_db(
        self, tenant_id: str
    ) -> AsyncGenerator[AsyncSession, None]:
        """Run tenant work on one AsyncSession; user_db writes use that connection."""
        with _user_workspace(tenant_id):
            async with get_async_session_context_manager(tenant_id) as db_session:
                previous_user_db = self.user_db
                self.user_db = SQLAlchemyUserDatabase[User, uuid.UUID](
                    db_session, User, OAuthAccount
                )
                try:
                    yield db_session
                finally:
                    self.user_db = previous_user_db

    async def get_by_email(self, user_email: str) -> User:
        tenant_id = _tenant_for_email(user_email)
        async with get_async_session_context_manager(tenant_id) as db_session:
            if MULTI_TENANT:
                tenant_user_db = SQLAlchemyUserDatabase[User, uuid.UUID](
                    db_session, User, OAuthAccount
                )
                user = await tenant_user_db.get_by_email(user_email)
            else:
                user = await self.user_db.get_by_email(user_email)

        if not user:
            raise exceptions.UserNotExists()

        return user

    async def verify(  # ty: ignore[invalid-method-override]
        self, token: str, password: str, request: Optional[Request] = None
    ) -> User:
        """The link proves the inbox and the password proves the registrant.
        With the link alone, the owner of an address, or a mail scanner that
        opens links, would activate an account that somebody else registered
        and holds the password of."""
        try:
            data = decode_jwt(
                token,
                self.verification_token_secret,
                [self.verification_token_audience],
            )
        except jwt.PyJWTError:
            raise exceptions.InvalidVerifyToken()

        try:
            user_id = data["sub"]
            email = data["email"]
        except KeyError:
            raise exceptions.InvalidVerifyToken()

        # Single-tenant: the injected self.user_db is already bound to the
        # correct schema.
        if not MULTI_TENANT:
            return await self._verify_in_workspace(user_id, email, password, request)

        # Verification can precede login. Resolve the workspace from the
        # signed email address even if the browser has another user's cookie.
        try:
            tenant_id = _tenant_for_email(email)
        except exceptions.UserNotExists:
            raise exceptions.InvalidVerifyToken()

        async with self._tenant_session_with_bound_user_db(tenant_id):
            return await self._verify_in_workspace(user_id, email, password, request)

    async def _verify_in_workspace(
        self, user_id: str, email: str, password: str, request: Optional[Request]
    ) -> User:
        user = await self.user_db.get_by_email(email)
        if user is None or not user.is_active:
            raise exceptions.InvalidVerifyToken()

        try:
            parsed_id = self.parse_id(user_id)
        except exceptions.InvalidID:
            raise exceptions.InvalidVerifyToken()

        if parsed_id != user.id:
            raise exceptions.InvalidVerifyToken()

        if user.is_verified:
            raise exceptions.UserAlreadyVerified()

        _verify_email_domain_strict(email)

        password_matches, _ = self.password_helper.verify_and_update(
            password, user.hashed_password
        )
        if not password_matches:
            raise OnyxError(OnyxErrorCode.INVALID_INPUT, VERIFY_WRONG_PASSWORD_CODE)

        verified_user = await self.user_db.update(user, {"is_verified": True})
        await self.on_after_verify(verified_user, request)
        return verified_user

    async def claim_unverified_account(self, user: User) -> User:
        """Verify an account for a person who proved the address without its
        password, through SSO or an email link. Somebody else may have
        registered it, so where verification matters their password and
        sessions stop working first."""
        if user.is_verified or not user.is_active:
            return user
        # Without required verification, an unverified account is a normal one
        # and its owner keeps the password.
        if user_needs_to_be_verified() or (
            user.email in get_default_admin_user_emails()
        ):
            await self._update(
                user, {"password": generate_password()}, password_is_known=False
            )
            await self.revoke_sessions(user)
        user = await self.user_db.update(user, {"is_verified": True})
        await self.on_after_verify(user)
        return user

    async def on_after_verify(
        self,
        user: User,
        request: Optional[Request] = None,  # noqa: ARG002
    ) -> None:
        # Verification proves the address: a seeded admin email gets admin
        # now, and with verification required so does the first verified user.
        is_default_admin = user.email in get_default_admin_user_emails()
        if not is_default_admin and not ADMIN_WAITS_FOR_VERIFICATION:
            return
        # The grant can wait on the membership lock.
        await asyncio.to_thread(
            _grant_verified_admin,
            user.id,
            is_default_admin=is_default_admin,
            source="email_verified",
        )

    async def create(
        self,
        user_create: schemas.UC | UserCreate,
        safe: bool = False,
        request: Optional[Request] = None,
    ) -> User:
        # Check for disposable emails FIRST so obvious throwaway domains are
        # rejected before hitting Google's siteverify API. Cheap local check.
        security_settings = get_security_settings()

        if safe and not MULTI_TENANT and not security_settings.password_auth_enabled:
            raise OnyxError(
                OnyxErrorCode.REGISTRATION_DISABLED,
                "Password signup is disabled. Sign in through your SSO provider.",
            )

        try:
            verify_email_domain(
                user_create.email,
                valid_email_domains=security_settings.valid_email_domains,
                is_registration=True,
            )
        except OnyxError as e:
            # Log blocked disposable email attempts
            if "Disposable email" in e.detail:
                domain = (
                    user_create.email.split("@")[-1]
                    if "@" in user_create.email
                    else "unknown"
                )
                logger.warning(
                    "Blocked disposable email registration attempt: %s",
                    domain,
                    extra={"email_domain": domain},
                )
            raise

        if request is not None:
            await enforce_signup_rate_limit(request)

        # Verify captcha if enabled (for cloud signup protection)
        from onyx.auth.captcha import (
            CaptchaAction,
            CaptchaVerificationError,
            is_captcha_enabled,
            verify_captcha_token,
        )

        if is_captcha_enabled() and request is not None:
            # Get captcha token from request body or headers
            captcha_token = None
            if hasattr(user_create, "captcha_token"):
                captcha_token = getattr(  # ods: ignore[getattr]
                    user_create, "captcha_token", None
                )

            # Also check headers as a fallback
            if not captcha_token:
                captcha_token = request.headers.get("X-Captcha-Token")

            try:
                await verify_captcha_token(captcha_token or "", CaptchaAction.SIGNUP)
            except CaptchaVerificationError as e:
                raise OnyxError(OnyxErrorCode.INVALID_INPUT, str(e))

        # We verify the password here to make sure it's valid before we proceed
        await self.validate_password(
            user_create.password, cast(schemas.UC, user_create)
        )

        user_count: int | None = None
        referral_source = (
            request.cookies.get("referral_source", None)
            if request is not None
            else None
        )

        tenant_id = await fetch_ee_implementation_or_noop(
            "onyx.server.tenants.provisioning",
            "get_or_provision_tenant",
            async_return_default_schema,
        )(
            email=user_create.email,
            referral_source=referral_source,
            request=request,
            signup_code=signup_code_from_request(request),
        )
        user: User

        token = CURRENT_TENANT_ID_CONTEXTVAR.set(tenant_id)
        try:
            async with get_async_session_context_manager(tenant_id) as db_session:
                # Check invite list based on deployment mode
                if MULTI_TENANT:
                    # Multi-tenant: Only require invite for existing tenants
                    # New tenant creation (first user) doesn't require an invite
                    user_count = await get_user_count()
                    if user_count > 0:
                        # Tenant already has users - require invite for new users
                        verify_email_is_invited(user_create.email)
                else:
                    # Single-tenant: the gate self-skips when invite-only is off
                    verify_email_is_invited(user_create.email)
                if MULTI_TENANT:
                    tenant_user_db = SQLAlchemyUserDatabase[User, uuid.UUID](
                        db_session, User, OAuthAccount
                    )
                    self.user_db = tenant_user_db

                is_first_user = await get_user_count() == 0

                # Lock + check on the same session that does the insert.
                existing = await self.user_db.session.run_sync(
                    lambda s: get_user_by_email(user_create.email, s)
                )
                if existing is None:
                    await _take_new_user_seat(self.user_db.session)

                user_created = False
                try:
                    user = await super().create(user_create, safe=safe, request=request)
                    user_created = True
                    if safe:
                        # The registrant chose this password. Every other
                        # caller passes a random one that nobody holds. Not
                        # recorded when a concurrent claim replaced it.
                        await record_password_sign_in(
                            self.user_db.session, user.id, user.hashed_password, None
                        )
                except IntegrityError as error:
                    # Race condition: another request created the same user after the
                    # pre-insert existence check but before our commit.
                    await self.user_db.session.rollback()
                    logger.warning(
                        "IntegrityError while creating user %s, assuming duplicate: %s",
                        user_create.email,
                        str(error),
                    )
                    try:
                        user = await self.get_by_email(user_create.email)
                    except exceptions.UserNotExists:
                        # Unexpected integrity error, surface it for handling upstream.
                        raise error

                    if MULTI_TENANT:
                        user_by_session = await get_user_from_async_session(
                            db_session, user.id
                        )
                        if user_by_session:
                            user = user_by_session

                    if (
                        user.account_type.is_web_login()
                        or not isinstance(user_create, UserCreate)
                        or not user_create.account_type.is_web_login()
                    ):
                        raise exceptions.UserAlreadyExists()

                    user = await self._upgrade_user_to_standard(
                        user, user_create, is_first_user, safe=safe
                    )
                except exceptions.UserAlreadyExists:
                    # This transaction can hold the seat lock, which the upgrade
                    # below takes on another connection.
                    await self.user_db.session.rollback()
                    user = await self.get_by_email(user_create.email)

                    # we must use the existing user in the session if it matches
                    # the user we just got by email. Note that this only applies
                    # to multi-tenant, due to the overwriting of the user_db
                    if MULTI_TENANT:
                        user_by_session = await get_user_from_async_session(
                            db_session, user.id
                        )
                        if user_by_session:
                            user = user_by_session

                    # Handle case where user has used product outside of web and is now creating an account through web
                    if (
                        user.account_type.is_web_login()
                        or not isinstance(user_create, UserCreate)
                        or not user_create.account_type.is_web_login()
                    ):
                        raise exceptions.UserAlreadyExists()

                    user = await self._upgrade_user_to_standard(
                        user, user_create, is_first_user, safe=safe
                    )
                if user_created:
                    await seed_pinned_personas_from_featured(
                        db_session=db_session, user=user
                    )
                remove_user_from_invited_users(user_create.email)
        finally:
            CURRENT_TENANT_ID_CONTEXTVAR.reset(token)
        return user

    async def _upgrade_user_to_standard(
        self, user: User, user_create: UserCreate, is_first_user: bool, safe: bool
    ) -> User:
        """Run the upgrade and return the reloaded user."""
        # Cache id before expire — accessing attrs on an expired object triggers
        # a sync lazy-load which raises MissingGreenlet in this async context.
        user_id = user.id
        try:
            # In a thread: this waits for the seat and membership locks.
            await asyncio.to_thread(
                self._upgrade_user_to_standard__sync,
                user_id,
                user_create,
                is_first_user,
                safe=safe,
            )
        finally:
            # Expire so this session re-fetches the row that the upgrade, or
            # another sign-up that won the race, changed.
            self.user_db.session.expire(user)
        return await self.user_db.get(user_id)  # ty: ignore[invalid-return-type]

    def _upgrade_user_to_standard__sync(
        self,
        user_id: uuid.UUID,
        user_create: UserCreate,
        is_first_user: bool,
        safe: bool,
    ) -> None:
        """Upgrade a non-web user to STANDARD + assign groups in one tx.

        Enforces the seat limit inside the same transaction when the
        upgrade flips an uncounted user (EXT_PERM_USER, SERVICE_ACCOUNT)
        into a counted one.

        ``safe`` marks the public register path, where the request body is
        untrusted and cannot decide is_verified.

        Raises:
            UserAlreadyExists: Another sign-up upgraded the account after the
                caller read it. Its password must stay.
        """
        seat_added = False
        with get_session_with_current_tenant() as sync_db:
            # Lock order, as in SCIM and activate_user: the seat lock, the user
            # row, then the membership lock. The seat check reads the locked row,
            # so take the seat lock before it is known to be needed.
            if not MULTI_TENANT:
                fetch_ee_implementation_or_noop(
                    "onyx.db.license", "acquire_seat_lock", None
                )(sync_db, get_current_tenant_id())
            # Not a full FOR UPDATE: that waits for a group sync, whose rows
            # reference this user.
            sync_user = fetch_user_by_id(
                sync_db, user_id, for_update=True, key_share=True
            )
            if sync_user:
                if sync_user.account_type.is_web_login():
                    raise exceptions.UserAlreadyExists()
                if _upgrade_will_add_seat(
                    sync_user, will_become_active=bool(sync_user.is_active)
                ):
                    enforce_seat_limit_locked(sync_db, seats_needed=1)
                    seat_added = True
                sync_user.hashed_password = self.password_helper.hash(
                    user_create.password
                )
                if safe:
                    # The registrant chose this password.
                    record_sign_in_method__no_commit(
                        sync_db, sync_user.id, SignInMethodKind.PASSWORD
                    )
                # A registrant must not self-verify an address they do not own.
                sync_user.is_verified = (
                    False if safe else (user_create.is_verified or False)
                )
                sync_user.account_type = AccountType.STANDARD
                _assign_default_groups__no_commit(
                    sync_db, sync_user, is_first_user=is_first_user
                )
                sync_db.commit()
            else:
                logger.warning(
                    "User %s not found in sync session during upgrade to standard; skipping upgrade",
                    user_id,
                )
        if seat_added:
            _invalidate_license_cache_after_seat_change()

    async def validate_password(  # ty: ignore[invalid-method-override]
        self, password: str, _: schemas.UC | models.UP
    ) -> None:
        settings = get_security_settings()
        if len(password) < settings.password_min_length:
            raise exceptions.InvalidPasswordException(
                reason=f"Password must be at least {settings.password_min_length} characters long."
            )
        if len(password) > settings.password_max_length:
            raise exceptions.InvalidPasswordException(
                reason=f"Password must not exceed {settings.password_max_length} characters."
            )
        if settings.password_require_uppercase and not any(
            char.isupper() for char in password
        ):
            raise exceptions.InvalidPasswordException(
                reason="Password must contain at least one uppercase letter."
            )
        if settings.password_require_lowercase and not any(
            char.islower() for char in password
        ):
            raise exceptions.InvalidPasswordException(
                reason="Password must contain at least one lowercase letter."
            )
        if settings.password_require_digit and not any(
            char.isdigit() for char in password
        ):
            raise exceptions.InvalidPasswordException(
                reason="Password must contain at least one number."
            )
        if settings.password_require_special_char and not any(
            char in PASSWORD_SPECIAL_CHARS for char in password
        ):
            raise exceptions.InvalidPasswordException(
                reason=f"Password must contain at least one special character from the following set: {PASSWORD_SPECIAL_CHARS}."
            )
        return

    async def _hold_sso_provider(self, sso_provider_id: int | None) -> None:
        """Share-lock the login's provider row in the current write transaction.
        A provider delete then waits for this write and removes its link too,
        and a row that is already gone fails the login before the write.
        Legacy env-configured logins have no row and pass None."""
        if sso_provider_id is None:
            return
        if not await lock_sso_provider_for_share(self.user_db.session, sso_provider_id):
            raise OnyxError(OnyxErrorCode.NOT_FOUND, "unknown OIDC provider")

    async def _rewrite_oauth_link(
        self, user: User, link: OAuthAccount, oauth_account_dict: dict[str, Any]
    ) -> User:
        return await self.user_db.update_oauth_account(
            user,
            # OAuthAccount implements OAuthAccountProtocol, but the type
            # checker cannot see it through the fastapi-users generics.
            link,  # ty: ignore[invalid-argument-type]
            oauth_account_dict,
        )

    @log_function_time()
    async def _insert_web_user(self, email: str, *, is_verified: bool) -> User:
        """Insert a standard web-login user with a random password nobody holds.

        Takes the seat-limit lock on the session that does the insert. Stops
        there: the caller links its identity first, then seeds the pinned
        agents and calls ``on_after_register``.
        """
        await _take_new_user_seat(self.user_db.session)
        password = self.password_helper.generate()
        return await self.user_db.create(
            {
                "email": email,
                "hashed_password": self.password_helper.hash(password),
                "is_verified": is_verified,
                "account_type": AccountType.STANDARD,
            }
        )

    async def _promote_placeholder_to_web_login(
        self, db_session: AsyncSession, user: User, *, is_verified: bool
    ) -> User:
        """Turn a placeholder row (EXT_PERM_USER, BOT) into the real account,
        commit, and return the reloaded row."""
        # Cache the id before the commit below expires `user`. Reading an
        # attribute off an expired object triggers a sync lazy load, which
        # raises MissingGreenlet in this async context.
        user_id = user.id
        seat_added = await db_session.run_sync(
            partial(_upgrade_placeholder_to_web_login__no_commit, user_id, is_verified)
        )
        await db_session.commit()
        if seat_added:
            _invalidate_license_cache_after_seat_change()

        self.user_db.session.expire(user)
        reloaded = await self.user_db.get(user_id)
        if reloaded is None:
            raise RuntimeError("Could not reload the user after promoting it.")
        return reloaded

    async def oauth_callback(  # ty: ignore[invalid-method-override]
        self,
        oauth_name: str,
        access_token: str,
        account_id: str,
        account_email: str,
        expires_at: Optional[int] = None,
        refresh_token: Optional[str] = None,
        request: Optional[Request] = None,
        *,
        associate_by_email: bool = False,
        is_verified_by_default: bool = False,
        allowed_email_domains_override: Sequence[str] | None = None,
        enforce_verified_domain: bool = False,
        sso_provider_id: int | None = None,
        start_new_team: bool = False,
    ) -> User:
        referral_source = (
            getattr(request.state, "referral_source", None)  # ods: ignore[getattr]
            if request
            else None
        )

        # A workspace-configured provider vouches for who someone is, never for
        # where they belong, so a pinned login (override set) skips provisioning
        # entirely and lets the invite gate below decide whether it admits them.
        override = SESSION_TENANT_OVERRIDE_CONTEXTVAR.get()
        tenant_id = override or await fetch_ee_implementation_or_noop(
            "onyx.server.tenants.provisioning",
            "get_or_provision_tenant",
            async_return_default_schema,
        )(
            email=account_email,
            referral_source=referral_source,
            request=request,
            oauth_name=oauth_name,
            account_id=account_id,
            start_new_team=start_new_team,
            # The cookie is SameSite=Lax, so it comes back with the IdP redirect.
            signup_code=signup_code_from_request(request),
        )

        if not tenant_id:
            raise OnyxError(OnyxErrorCode.UNAUTHENTICATED, "User not found")

        async with self._tenant_session_with_bound_user_db(tenant_id) as db_session:
            verify_email_in_whitelist(account_email, tenant_id, oauth_name, account_id)
            try:
                # Strict: with no provider list, the workspace list is the
                # only one. The fallback defaults usually allow every domain.
                oauth_security_settings = get_security_settings(allow_fallback=False)
            except Exception as e:
                logger.exception(
                    "Could not read the security settings for %s", tenant_id
                )
                raise OnyxError(
                    OnyxErrorCode.SERVICE_UNAVAILABLE,
                    "Could not check the sign-in settings. Try again in a moment.",
                ) from e
            effective_valid_email_domains = (
                allowed_email_domains_override
                if allowed_email_domains_override is not None
                else oauth_security_settings.valid_email_domains
            )
            verify_email_domain(
                account_email,
                valid_email_domains=effective_valid_email_domains,
            )

            if override is not None and enforce_verified_domain:
                # Current active members are exempt from the domain gate.
                already_member = fetch_ee_implementation_or_noop(
                    "onyx.db.user_tenant_mapping", "is_active_member", False
                )(tenant_id, account_email, (oauth_name, account_id))
                if not already_member and not fetch_ee_implementation_or_noop(
                    "onyx.db.tenant_sso_domain", "is_email_domain_verified", False
                )(tenant_id, account_email):
                    raise OnyxError(
                        OnyxErrorCode.UNAUTHORIZED,
                        "This workspace has not verified your email domain for "
                        "single sign-on.",
                    )

            oauth_account_dict = {
                "oauth_name": oauth_name,
                "access_token": access_token,
                "account_id": account_id,
                "account_email": account_email,
                "expires_at": expires_at,
                "refresh_token": refresh_token,
            }

            user: User | None = None

            try:
                # Attempt to get user by OAuth account
                user = await self.get_by_oauth_account(oauth_name, account_id)

            except exceptions.UserNotExists:
                try:
                    # The user_db adapter returns None for a missing email, it
                    # does not raise UserNotExists like the manager method.
                    user = await self.user_db.get_by_email(account_email)
                    if user is None:
                        raise exceptions.UserNotExists()
                    # No link matched this subject, so any link this provider holds on
                    # the row is stale: the IdP re-issued its subjects (a new Entra
                    # app registration).
                    stale_link: OAuthAccount | None = next(
                        (
                            link
                            for link in user.oauth_accounts
                            if link.oauth_name == oauth_name
                        ),
                        None,
                    )

                    # Placeholders (EXT_PERM_USER, bots) carry no credentials or
                    # sessions, so neither check applies and the upgrade claims them.
                    if user.account_type.is_web_login():
                        # Linking commits, so a disabled row comes back unlinked.
                        # Linking would hand it to this identity on reactivation.
                        if not user.is_active:
                            return user

                        # An owned row must not take a second provider, and a
                        # rename stops the address identifying the row. Each has
                        # an admin-gated window, since neither proves the holder.
                        relink_allowed: bool = (
                            stale_link is not None
                            and oauth_security_settings.allow_same_provider_subject_relink
                        )
                        renamed_claim_allowed: bool = (
                            not user.oauth_accounts
                            and oauth_security_settings.allow_renamed_account_claim
                        )
                        if not associate_by_email and (
                            (user.prior_emails and not renamed_claim_allowed)
                            or (user.oauth_accounts and not relink_allowed)
                        ):
                            raise exceptions.UserAlreadyExists()

                    await self._hold_sso_provider(sso_provider_id)
                    # Rewrite rather than append: an appended link would leave the
                    # dead subject and its refresh token on the row.
                    if stale_link is None:
                        user = await self.user_db.add_oauth_account(
                            user, oauth_account_dict
                        )
                    else:
                        logger.notice(
                            "Relinked %s login for user %s from subject %s to %s",
                            oauth_name,
                            user.id,
                            stale_link.account_id,
                            account_id,
                        )
                        user = await self._rewrite_oauth_link(
                            user, stale_link, oauth_account_dict
                        )

                except exceptions.UserNotExists:
                    # OAuth-created accounts are not subject to the dotted-Gmail
                    # signup block: the provider vouches for one canonical email
                    # per account, so dot-alias abuse isn't possible here.
                    verify_email_domain(
                        account_email,
                        valid_email_domains=effective_valid_email_domains,
                    )

                    user = await self._insert_web_user(
                        account_email, is_verified=is_verified_by_default
                    )
                    await self._hold_sso_provider(sso_provider_id)
                    await self.user_db.add_oauth_account(user, oauth_account_dict)
                    await seed_pinned_personas_from_featured(
                        db_session=db_session, user=user
                    )
                    await self.on_after_register(user, request)

            else:
                # User exists, update OAuth account if needed
                if user is not None:  # Add explicit check
                    for existing_oauth_account in user.oauth_accounts:
                        if (
                            existing_oauth_account.account_id == account_id
                            and existing_oauth_account.oauth_name == oauth_name
                        ):
                            await self._hold_sso_provider(sso_provider_id)
                            user = await self._rewrite_oauth_link(
                                user, existing_oauth_account, oauth_account_dict
                            )

            if user is None:
                raise RuntimeError("OAuth callback has no user after account lookup.")

            # The OAuth account write committed and released its provider lock.
            # Reacquire it before either catalog write can create a subject link.
            await self._hold_sso_provider(sso_provider_id)
            if override is not None:
                # A pinned login skipped the provisioning that records
                # membership. Record it here, before the link below needs the row.
                # In a thread: a first login waits for the seat lock and Stripe.
                await asyncio.to_thread(
                    fetch_ee_implementation_or_noop(
                        "onyx.db.user_tenant_mapping",
                        "ensure_tenant_membership",
                        None,
                    ),
                    user.email,
                    tenant_id,
                    oauth_name,
                    account_id,
                )

            # Keyed on the stored email rather than the one the IdP just sent.
            # The membership row moves onto the new address at the rekey below.
            fetch_ee_implementation_or_noop(
                "onyx.db.user_tenant_mapping", "record_oauth_identity", None
            )(user.email, tenant_id, oauth_name, account_id)

            # The provider is authoritative for the address, so adopt it when it
            # moves. Not gated on multi-tenant: single-tenant reaches the same
            # user by subject and so arrives here with a stale email too.
            email_reconcile_result = await db_session.run_sync(
                partial(reconcile_user_email__no_commit, user.id, account_email)
            )
            replaced_email: str | None = None
            if email_reconcile_result is not None:
                replaced_email, reconciled_prior_emails = email_reconcile_result
                # Retire the consumed invite before the rename commits. A failure
                # afterwards leaves it able to authorize the address's next holder,
                # and no later login reports that address again.
                remove_user_from_invited_users(replaced_email)
                await db_session.commit()
                user.email = account_email.lower()
                user.prior_emails = reconciled_prior_emails

            oauth_identities = [
                (oauth_account.oauth_name, oauth_account.account_id)
                for oauth_account in user.oauth_accounts
            ]

            rekey_tenant_mapping_after_login(
                user.email, tenant_id, oauth_identities, replaced_email
            )

            # NOTE: Most IdPs have very short expiry times, and we don't want to force the user to
            # re-authenticate that frequently, so by default this is disabled
            track_external_idp_expiry = (
                oauth_security_settings.track_external_idp_expiry
            )
            if expires_at and track_external_idp_expiry:
                oidc_expiry = datetime.fromtimestamp(expires_at, tz=timezone.utc)
                await self.user_db.update(
                    user, update_dict={"oidc_expiry": oidc_expiry}
                )

            # Handle case where user has used product outside of web and is now creating an account through web
            if not user.account_type.is_web_login():
                # Runs on this session, which already holds the `"user"` row
                # lock taken by reconcile_user_email__no_commit above. A second
                # connection would wait on that lock for the whole callback.
                # The reload lets downstream code (e.g. the oidc_expiry check)
                # see the upgraded fields.
                user = await self._promote_placeholder_to_web_login(
                    db_session, user, is_verified=is_verified_by_default
                )
            elif is_verified_by_default:
                user = await self.claim_unverified_account(user)

            # this is needed if an organization toggles track_external_idp_expiry from
            # true to false; otherwise the oidc expiry will always be old and the user
            # will never be able to login.
            if user.oidc_expiry is not None and not track_external_idp_expiry:
                await self.user_db.update(user, {"oidc_expiry": None})
                user.oidc_expiry = None  # ty: ignore[invalid-assignment]
            remove_user_from_invited_users_after_login(user.email, user.id, tenant_id)
            # The share lock keeps a provider delete from leaving this row.
            await self._hold_sso_provider(sso_provider_id)
            await record_sign_in_method(
                self.user_db.session,
                user.id,
                SignInMethodKind.SSO,
                sso_provider_id=sso_provider_id,
                # A login from environment credentials has no provider row.
                legacy_oauth_name=oauth_name if sso_provider_id is None else None,
                oauth_name=oauth_name,
            )

            self._login = _AuthenticatedLogin(user, tenant_id, (oauth_name, account_id))
            return user

    async def magic_link_login(
        self,
        email: str,
        request: Optional[Request] = None,
        *,
        start_new_team: bool = False,
        referral_source: str | None = None,
        signup_code: str | None = None,
    ) -> User:
        """Sign in the holder of ``email`` after they clicked the link we mailed.

        The click proves the inbox, so a new user is created verified, with a
        random password nobody holds. The tenant is resolved or created only
        here, never when the link is requested, so a made-up address leaves
        nothing behind. On the playground the provisioning step runs the
        sign-up rules and refuses with a ``PLAYGROUND_*`` code that the web
        turns into a page.

        Shares the user creation and the placeholder promotion with
        ``oauth_callback``. There is no OAuth account to link: the address is
        the identity.
        """
        tenant_id = await fetch_ee_implementation_or_noop(
            "onyx.server.tenants.provisioning",
            "get_or_provision_tenant",
            async_return_default_schema,
        )(
            email=email,
            referral_source=referral_source,
            request=request,
            start_new_team=start_new_team,
            signup_code=signup_code,
        )
        if not tenant_id:
            raise RuntimeError("Tenant provisioning returned no tenant.")

        async with self._tenant_session_with_bound_user_db(tenant_id) as db_session:
            verify_email_in_whitelist(email, tenant_id)
            try:
                # Strict: the fallback defaults usually allow every domain,
                # which would let a blocked domain in while the read fails.
                security_settings = get_security_settings(allow_fallback=False)
            except Exception as e:
                logger.exception(
                    "Could not read the security settings for %s", tenant_id
                )
                # The token is already used up, so the same link cannot work.
                raise OnyxError(
                    OnyxErrorCode.SERVICE_UNAVAILABLE,
                    "Could not check the sign-in settings. "
                    "Request a new link in a moment.",
                ) from e
            valid_email_domains = security_settings.valid_email_domains
            verify_email_domain(email, valid_email_domains=valid_email_domains)

            user = await self.user_db.get_by_email(email)
            if user is None:
                verify_email_domain(
                    email,
                    valid_email_domains=valid_email_domains,
                    is_registration=True,
                )
                try:
                    user = await self._insert_web_user(email, is_verified=True)
                except IntegrityError as error:
                    # Another request inserted a row for this address after the
                    # lookup above, as in ``create``: a second link, a password
                    # sign-up or a permission sync. It is an existing account
                    # now, so it takes the checks below.
                    await db_session.rollback()
                    logger.warning(
                        "IntegrityError on magic link sign-up, assuming duplicate: %s",
                        error,
                    )
                    user = await self.user_db.get_by_email(email)
                    if user is None:
                        raise error
                else:
                    await seed_pinned_personas_from_featured(
                        db_session=db_session, user=user
                    )
                    await self.on_after_register(user, request)

            if user.oidc_expiry and user.oidc_expiry < datetime.now(timezone.utc):
                # The account's session follows its SSO provider, and that
                # session has ended. A session from the link would be refused
                # on the next request, so send the person to SSO now.
                raise OnyxError(OnyxErrorCode.UNAUTHORIZED, MAGIC_LINK_USE_SSO_CODE)
            if not user.account_type.is_web_login():
                # A permission-sync placeholder for this address becomes the
                # real account, the same way a first OAuth login claims it.
                user = await self._promote_placeholder_to_web_login(
                    db_session, user, is_verified=True
                )
            else:
                user = await self.claim_unverified_account(user)

            remove_user_from_invited_users_after_login(user.email, user.id, tenant_id)
            await record_sign_in_method(
                self.user_db.session, user.id, SignInMethodKind.EMAIL_LINK
            )
            self._login = _AuthenticatedLogin(user, tenant_id)
            return user

    async def on_after_login(
        self,
        user: User,
        request: Optional[Request] = None,
        response: Optional[Response] = None,
    ) -> None:
        try:
            if response and request and ANONYMOUS_USER_COOKIE_NAME in request.cookies:
                response.delete_cookie(
                    ANONYMOUS_USER_COOKIE_NAME,
                    # Ensure cookie deletion doesn't override other cookies by setting the same path/domain
                    path="/",
                    domain=None,
                    secure=WEB_DOMAIN.startswith("https"),
                )
                logger.debug("Deleted anonymous user cookie for user %s", user.email)
        except Exception:
            logger.exception("Error deleting anonymous user cookie")

        tenant_id = (await self._login_for_user(user)).tenant_id
        with _user_workspace(tenant_id):
            mt_cloud_identify_user(
                distinct_id=str(user.id),
                email=user.email,
                request=request,
            )

            # The grant can wait on the membership lock.
            await asyncio.to_thread(grant_first_admin_if_missing, user)

            emit_audit_event(
                AuditAction.LOGIN,
                AuditOutcome.SUCCESS,
                actor=AuditActor(user_id=str(user.id), email=user.email),
            )

    async def on_after_register(
        self, user: User, request: Optional[Request] = None
    ) -> None:
        tenant_id = await resolve_tenant_for_user(user.email, request)

        user_count = None
        is_admin = False
        token = CURRENT_TENANT_ID_CONTEXTVAR.set(tenant_id)
        try:
            user_count = await get_user_count()
            logger.debug("Current tenant user count: %s", user_count)

            mt_cloud_identify_user(
                distinct_id=str(user.id),
                email=user.email,
                request=request,
                tenant_id=tenant_id,
            )

            mt_cloud_telemetry(
                tenant_id=tenant_id,
                distinct_id=str(user.id),
                event=MilestoneRecordType.USER_SIGNED_UP,
            )

            if user_count == 1:
                mt_cloud_telemetry(
                    tenant_id=tenant_id,
                    distinct_id=str(user.id),
                    event=MilestoneRecordType.TENANT_CREATED,
                )

            # Assign user to the appropriate default group (Admin or Basic).
            # Must happen inside the try block while tenant context is active,
            # otherwise get_session_with_current_tenant() targets the wrong schema.
            # In a thread: this waits for the membership lock. A request that holds
            # the lock can need the event loop to end its transaction.
            is_admin = await asyncio.to_thread(
                _assign_default_groups, user, is_first_user=user_count == 1
            )

            # The workspace creator answers the playground's onboarding. A
            # failure costs the onboarding, not the sign-up.
            if IS_PLAYGROUND and user_count == 1:
                try:
                    seed_onboarding(user.id)
                except Exception:
                    logger.exception("Could not start the playground onboarding")

        finally:
            CURRENT_TENANT_ID_CONTEXTVAR.reset(token)

        # Fetch EE PostHog functions if available
        get_marketing_posthog_cookie_name = fetch_ee_implementation_or_noop(
            module="onyx.utils.posthog_client",
            attribute="get_marketing_posthog_cookie_name",
            noop_return_value=None,
        )
        parse_posthog_cookie = fetch_ee_implementation_or_noop(
            module="onyx.utils.posthog_client",
            attribute="parse_posthog_cookie",
            noop_return_value=None,
        )
        capture_and_sync_with_alternate_posthog = fetch_ee_implementation_or_noop(
            module="onyx.utils.posthog_client",
            attribute="capture_and_sync_with_alternate_posthog",
            noop_return_value=None,
        )

        if (
            request
            and user_count is not None
            and (marketing_cookie_name := get_marketing_posthog_cookie_name())
            and (marketing_cookie_value := request.cookies.get(marketing_cookie_name))
            and (parsed_cookie := parse_posthog_cookie(marketing_cookie_value))
        ):
            marketing_anonymous_id = parsed_cookie["distinct_id"]

            # Technically, USER_SIGNED_UP is only fired from the cloud site when
            # it is the first user in a tenant. However, it is semantically correct
            # for the marketing site and should probably be refactored for the cloud site
            # to also be semantically correct.
            properties = {
                "email": user.email,
                "onyx_cloud_user_id": str(user.id),
                "tenant_id": str(tenant_id) if tenant_id else None,
                "account_type": user.account_type.value,
                "is_first_user": user_count == 1,
                "source": "marketing_site_signup",
                "conversion_timestamp": datetime.now(timezone.utc).isoformat(),
            }

            # Add all other values from the marketing cookie (featureFlags, etc.)
            for (
                key,
                value,
            ) in parsed_cookie.items():
                if key != "distinct_id":
                    properties.setdefault(key, value)

            capture_and_sync_with_alternate_posthog(
                alternate_distinct_id=marketing_anonymous_id,
                event=MilestoneRecordType.USER_SIGNED_UP,
                properties=properties,
            )

        logger.debug("User %s has registered.", user.id)

        emit_audit_event(
            AuditAction.REGISTER,
            AuditOutcome.SUCCESS,
            actor=AuditActor(user_id=str(user.id), email=user.email),
            # This is the only record of the first-user and
            # DEFAULT_ADMIN_USER_EMAILS admin grants; neither one goes through
            # the admin-access route.
            extra={"is_admin": is_admin},
        )

    async def on_after_forgot_password(
        self,
        user: User,
        token: str,
        request: Optional[Request] = None,  # noqa: ARG002
    ) -> None:
        # Return silently so the response matches the one for an unknown address.
        if not user.account_type.allows_password_login() or is_api_key_email_address(
            user.email
        ):
            logger.warning("Refused password reset for non-login account %s", user.id)
            return
        if not EMAIL_CONFIGURED:
            logger.error(
                "Email is not configured. Please configure email in the admin panel"
            )
            raise OnyxError(
                OnyxErrorCode.SERVICE_UNAVAILABLE,
                "Email sending has not been configured for this deployment.",
            )
        tenant_id = _tenant_for_email(user.email)
        if MULTI_TENANT:
            # FastAPI Users signs the user ID and password fingerprint. Include
            # their workspace in that token without extending its expiration.
            claims = self._reset_claims(token)
            claims["tenant_id"] = tenant_id
            token = generate_jwt(claims, self.reset_password_token_secret)

        with _user_workspace(tenant_id):
            try:
                send_forgot_password_email(user.email, token=token)
            except Exception as e:
                logger.error(
                    "Failed to send password reset email to %s: %s", user.email, e
                )
                raise OnyxError(
                    OnyxErrorCode.SERVICE_UNAVAILABLE,
                    "Failed to send the password reset email.",
                ) from e

            emit_audit_event(
                AuditAction.PASSWORD_FORGOT,
                AuditOutcome.SUCCESS,
                actor=AuditActor(user_id=str(user.id), email=user.email),
            )

    def _reset_claims(self, token: str) -> dict[str, Any]:
        try:
            return decode_jwt(
                token,
                self.reset_password_token_secret,
                [self.reset_password_token_audience],
            )
        except jwt.PyJWTError as exc:
            raise exceptions.InvalidResetPasswordToken() from exc

    async def reset_password(
        self, token: str, password: str, request: Request | None = None
    ) -> User:
        if not MULTI_TENANT:
            return await super().reset_password(token, password, request)

        claims = self._reset_claims(token)
        tenant_id = claims.get("tenant_id")
        if (
            not isinstance(tenant_id, str)
            or not is_workspace_id(tenant_id)
            or not await asyncio.to_thread(tenant_schema_exists, tenant_id)
        ):
            raise exceptions.InvalidResetPasswordToken()

        try:
            user_id = self.parse_id(claims["sub"])
        except (KeyError, exceptions.InvalidID) as exc:
            raise exceptions.InvalidResetPasswordToken() from exc

        async with self._tenant_session_with_bound_user_db(tenant_id) as session:
            # Serialize redemptions before FastAPI Users reads the password fingerprint.
            email = await lock_user_for_password_change(session, user_id)
            check = fetch_ee_implementation_or_noop(
                "onyx.db.user_tenant_mapping", "is_active_member", False
            )
            if email is None or not await asyncio.to_thread(check, tenant_id, email):
                raise exceptions.InvalidResetPasswordToken()
            return await super().reset_password(token, password, request)

    async def on_after_reset_password(
        self,
        user: User,
        request: Optional[Request] = None,  # noqa: ARG002
    ) -> None:
        await self.revoke_sessions(user)
        emit_audit_event(
            AuditAction.PASSWORD_RESET,
            AuditOutcome.SUCCESS,
            actor=AuditActor(user_id=str(user.id), email=user.email),
        )

    async def on_after_request_verify(
        self,
        user: User,
        token: str,
        request: Optional[Request] = None,  # noqa: ARG002
    ) -> None:
        if not EMAIL_CONFIGURED:
            logger.error(
                "Email is not configured. Please configure email in the admin panel"
            )
            raise OnyxError(
                OnyxErrorCode.SERVICE_UNAVAILABLE,
                "Email sending has not been configured for this deployment.",
            )

        verify_email_domain(
            user.email,
            valid_email_domains=get_security_settings().valid_email_domains,
        )

        # Never log the verification token: it is a replayable credential that
        # marks the account verified, and the log stream is a wider audience
        # than the intended email channel.
        logger.notice("Verification requested for user %s", user.id)

        # Branding and audit attribution belong to the address owner even
        # when the browser carries a different workspace's cookie.
        tenant_id = _tenant_for_email(user.email)
        with _user_workspace(tenant_id):
            try:
                user_count = await get_user_count()
                send_user_verification_email(
                    user.email, token, new_organization=user_count == 1
                )
                emit_audit_event(
                    AuditAction.EMAIL_VERIFY,
                    AuditOutcome.SUCCESS,
                    actor=AuditActor(user_id=str(user.id), email=user.email),
                )
            except Exception as e:
                # The count, the branding lookup and the SMTP call all land here,
                # so on-call needs the traceback to tell which one broke.
                logger.exception("Failed to send verification email to %s", user.email)
                raise OnyxError(
                    OnyxErrorCode.SERVICE_UNAVAILABLE,
                    "Failed to send the verification email.",
                ) from e

    @log_function_time()
    async def authenticate(
        self, credentials: OAuth2PasswordRequestForm
    ) -> Optional[User]:
        email = credentials.username

        def _audit_login_failure(
            outcome: AuditOutcome = AuditOutcome.FAILURE,
        ) -> None:
            count_failure(LoginFailure.PASSWORD)
            emit_audit_event(
                AuditAction.LOGIN_FAILURE,
                outcome,
                actor=AuditActor(email=email),
            )

        if not MULTI_TENANT and not get_security_settings().password_auth_enabled:
            _audit_login_failure(AuditOutcome.DENIED)
            raise BasicAuthenticationError(detail="PASSWORD_LOGIN_DISABLED")

        tenant_id: str | None = None
        try:
            tenant_id = _tenant_for_email(email)
        except OnyxError:
            # Ambiguous membership is actionable, so it has to reach the caller
            # rather than be flattened into a generic credential failure.
            raise
        except Exception as e:
            logger.warning(
                "User attempted to login with invalid credentials: %s", str(e)
            )

        if not tenant_id:
            self.password_helper.hash(credentials.password)
            # An unknown address must not be attributed to a browser cookie.
            with _user_workspace(None):
                _audit_login_failure()
            return None

        async with self._tenant_session_with_bound_user_db(tenant_id):
            user = await self.user_db.get_by_email(email)
            if user is None:
                self.password_helper.hash(credentials.password)
                _audit_login_failure()
                return None

            if not user.account_type.allows_password_login():
                _audit_login_failure(AuditOutcome.DENIED)
                raise BasicAuthenticationError(
                    detail="NO_WEB_LOGIN_AND_HAS_NO_PASSWORD",
                )

            verified, updated_password_hash = self.password_helper.verify_and_update(
                credentials.password, user.hashed_password
            )
            if not verified:
                _audit_login_failure()
                return None

            # After the password check, so the answer does not show which
            # addresses have an account. The list is operator-locked on
            # multi-tenant, as password login is.
            if not MULTI_TENANT and not email_passes_workspace_domains(user.email):
                _audit_login_failure(AuditOutcome.DENIED)
                raise BasicAuthenticationError(detail="EMAIL_DOMAIN_NOT_ALLOWED")

            # The user proved that they know the password. A concurrent
            # request can replace it (an SSO claim, a reset): then this
            # sign-in fails, so no session comes from the old password.
            if not await record_password_sign_in(
                self.user_db.session,
                user.id,
                user.hashed_password,
                updated_password_hash,
            ):
                _audit_login_failure()
                return None

            self._login = _AuthenticatedLogin(user, tenant_id)
            return user

    async def reset_password_as_admin(self, user_id: uuid.UUID) -> str:
        """Admin-only. Generate a random password for a user, sign out all of
        their sessions, revoke their PATs, and return the password."""
        user = await self.get(user_id)
        new_password = generate_password()
        await self._update(user, {"password": new_password})
        await self.revoke_sessions(user)
        return new_password

    async def remove_password(self, user_id: uuid.UUID) -> None:
        """Take the password from a user: replace it with a random
        one that nobody holds, sign out all of their sessions and revoke
        their PATs."""
        user = await self.get(user_id)
        await self._update(
            user, {"password": generate_password()}, password_is_known=False
        )
        # Sessions, then PATs again: a live session can make a new PAT.
        await self.revoke_access(user_id)

    async def change_password_if_old_matches(
        self,
        user: User,
        old_password: str,
        new_password: str,
        keep_token: str | None = None,
    ) -> None:
        """
        For normal users to change password if they know the old one. Signs
        out the user's other sessions and revokes their PATs; ``keep_token`` is
        the caller's session.
        Raises 400 if old password doesn't match.
        """
        verified, updated_password_hash = self.password_helper.verify_and_update(
            old_password, user.hashed_password
        )
        if not verified:
            raise OnyxError(OnyxErrorCode.INVALID_INPUT, "Invalid current password")

        # If the hash was upgraded behind the scenes, we can keep it before setting the new password:
        if updated_password_hash:
            user.hashed_password = updated_password_hash

        # Now apply and validate the new password
        await self._update(user, {"password": new_password})
        await self.revoke_sessions(user, keep_token=keep_token)

    async def _update(
        self,
        user: User,
        update_dict: dict[str, Any],
        *,
        password_is_known: bool = True,
    ) -> User:
        """
        Every password write also revokes all of ``user``'s PATs, in the same
        commit as the new hash. API keys belong to service accounts and are
        not affected.

        The same commit sets the user's PASSWORD sign-in method. The person
        who set, changed or reset a password knows it, and an admin reset
        hands the new password to the user. A caller that writes a random
        password that nobody holds passes ``password_is_known=False``.
        """
        new_password = update_dict.get("password")
        if new_password is None:
            return await super()._update(user, update_dict)

        # Validate before staging, so a rejected password leaves nothing pending.
        await self.validate_password(new_password, user)
        # Reset links already hold this lock during fingerprint validation.
        # All password writers must take it before locking any PAT rows.
        if await lock_user_for_password_change(self.user_db.session, user.id) is None:
            raise exceptions.UserNotExists()
        revoked_pat_count = await revoke_all_pats_for_user__no_commit(
            self.user_db.session, user.id
        )
        await set_password_sign_in__no_commit(
            self.user_db.session, user.id, password_is_known
        )
        updated_user = await super()._update(user, update_dict)
        logger.info(
            "Revoked %d personal access token(s) for user %s after a password change",
            revoked_pat_count,
            user.id,
        )
        return updated_user

    async def record_sso_sign_in(self, user: User, provider_id: int) -> None:
        """Record a sign-in through a provider that the user manager did not
        run (SAML). The share lock keeps a provider delete from leaving this
        row, and a provider that is already gone fails the login."""
        await self._hold_sso_provider(provider_id)
        await record_sign_in_method(
            self.user_db.session,
            user.id,
            SignInMethodKind.SSO,
            sso_provider_id=provider_id,
        )

    async def revoke_access(self, user_id: uuid.UUID) -> None:
        """Admin-only. Sign out all of a user's sessions and revoke their
        PATs, after one of their sign-in methods is taken away."""
        user = await self.get(user_id)
        # Sessions first: a live session can make a new PAT.
        await self.revoke_sessions(user)
        if await lock_user_for_password_change(self.user_db.session, user.id) is None:
            raise exceptions.UserNotExists()
        await revoke_all_pats_for_user__no_commit(self.user_db.session, user.id)
        await self.user_db.session.commit()

    async def revoke_sessions(self, user: User, keep_token: str | None = None) -> None:
        """
        Signs out every session of ``user`` (cookie and mobile bearer) except
        ``keep_token``. JWT sessions are stateless and stay valid until expiry.
        """
        if AUTH_BACKEND == AuthBackend.REDIS:
            await TenantAwareRedisStrategy().revoke_user_sessions(
                str(user.id), keep_token=keep_token
            )
        elif AUTH_BACKEND == AuthBackend.POSTGRES:
            await delete_access_tokens_for_user(
                self.user_db.session, user.id, keep_token=keep_token
            )
        else:
            logger.warning(
                "Cannot revoke sessions for user %s: JWT sessions are stateless",
                user.id,
            )


async def get_user_manager(
    user_db: SQLAlchemyUserDatabase = Depends(get_user_db),
) -> AsyncGenerator[UserManager, None]:
    yield UserManager(user_db)


# Native mobile clients can't use the HttpOnly auth cookie above, so they
# authenticate with the SAME stateful session token returned/refreshed as a
# Bearer value (Authorization header) via this transport. `tokenUrl` is only
# used for OpenAPI docs. The token itself is identical to the web cookie value
# (see `mobile_auth_backend` below).
#
# API keys / PATs also ride in the Authorization header; for those the session
# strategy's read_token simply finds nothing and the request falls through to
# Onyx's own API-key/PAT handlers (see `optional_user`).
bearer_transport = BearerTransport(tokenUrl="auth/mobile/login")


def get_session_token_from_request(request: Request) -> str | None:
    """The session token ``optional_user`` accepted for this request, if any.
    None for API key / PAT requests."""
    token = request.scope.get("state", {}).get("authenticated_session_token")
    return token if isinstance(token, str) and token else None


T = TypeVar("T", covariant=True)
ID = TypeVar("ID", contravariant=True)


# Protocol for strategies that support token refreshing without inheritance.
class RefreshableStrategy(Protocol):
    """Protocol for authentication strategies that support token refreshing."""

    async def refresh_token(self, token: Optional[str], user: Any) -> str:
        """
        Refresh an existing token by extending its lifetime.
        Returns either the same token with extended expiration or a new token.
        """
        ...


_REFRESH_WATCH_ATTEMPTS = 3


class TenantAwareRedisStrategy(RedisStrategy[User, uuid.UUID]):
    """
    A custom strategy that fetches the actual async Redis connection inside each method.
    We do NOT pass a synchronous or "coroutine" redis object to the constructor.

    Token values embed their logical expiry and outlive it by a grace window;
    see ``onyx/auth/session_tokens.py``.
    """

    def __init__(
        self,
        lifetime_seconds: Optional[int] = SESSION_EXPIRE_TIME_SECONDS,
        key_prefix: str = REDIS_AUTH_KEY_PREFIX,
        login_tenant: Callable[[User], Awaitable[str]] | None = None,
    ):
        self._login_tenant = login_tenant
        self.lifetime_seconds = lifetime_seconds
        self.key_prefix = key_prefix

    async def write_token(self, user: User) -> str:
        # no-direct-redis: allow session store for AUTH_BACKEND=redis
        redis = await get_async_redis_connection()

        # The token names the workspace every later request runs against, so it
        # has to agree with the one the login actually entered.
        if self._login_tenant is None:
            tenant_id = await resolve_tenant_for_user(user.email)
        else:
            tenant_id = await self._login_tenant(user)

        now = datetime.now(timezone.utc)
        token = secrets.token_urlsafe()
        await redis.set(
            f"{self.key_prefix}{token}",
            build_session_token_value(
                user_id=str(user.id),
                tenant_id=tenant_id,
                issued_at=now,
                expires_at=compute_session_expires_at(now, self.lifetime_seconds),
            ),
            ex=physical_session_ttl_seconds(self.lifetime_seconds),
        )
        await self._index_session(str(user.id), token)
        return token

    async def _index_session(self, user_id: str, token: str) -> None:
        # Per-user set of session tokens, so revoke_user_sessions needs no scan.
        # It lives as long as the user's newest session; members whose token
        # key has expired are pruned here.
        # no-direct-redis: allow session store for AUTH_BACKEND=redis
        redis = await get_async_redis_connection()
        index_key = f"{REDIS_USER_SESSIONS_KEY_PREFIX}{user_id}"
        members = list(
            await cast(Awaitable[set[bytes | str]], redis.smembers(index_key))
        )
        if members:
            pipe = redis.pipeline(transaction=False)
            for member in members:
                member_token = member.decode() if isinstance(member, bytes) else member
                pipe.exists(f"{self.key_prefix}{member_token}")
            exists = await pipe.execute()
            expired = [m for m, found in zip(members, exists, strict=True) if not found]
            if expired:
                await cast(Awaitable[int], redis.srem(index_key, *expired))
        await cast(Awaitable[int], redis.sadd(index_key, token))
        ttl = physical_session_ttl_seconds(self.lifetime_seconds)
        if ttl is not None:
            await redis.expire(index_key, ttl)

    async def revoke_user_sessions(
        self, user_id: str, keep_token: str | None = None
    ) -> None:
        """
        Tombstones every indexed session of the user except ``keep_token``.
        Sessions written before the index existed are not covered until they
        are refreshed.
        """
        # no-direct-redis: allow session store for AUTH_BACKEND=redis
        redis = await get_async_redis_connection()
        index_key = f"{REDIS_USER_SESSIONS_KEY_PREFIX}{user_id}"
        members = await cast(Awaitable[set[bytes | str]], redis.smembers(index_key))
        for member in members:
            token = member.decode() if isinstance(member, bytes) else member
            if token == keep_token:
                continue
            token_key = f"{self.key_prefix}{token}"
            raw_value = await redis.get(token_key)
            result = classify_session_token_value(raw_value)
            if not isinstance(result, SessionRejection) and result.sub == user_id:
                await redis.set(
                    token_key,
                    build_session_tombstone_value(raw_value, fallback_user_id=user_id),
                    ex=SESSION_TOKEN_GRACE_PERIOD_SECONDS,
                )
            await cast(Awaitable[int], redis.srem(index_key, member))

    async def read_token(
        self, token: Optional[str], user_manager: BaseUserManager[User, uuid.UUID]
    ) -> Optional[User]:
        if token is None:
            return None

        # no-direct-redis: allow session store for AUTH_BACKEND=redis
        redis = await get_async_redis_connection()
        raw_value = await redis.get(f"{self.key_prefix}{token}")
        if raw_value is None and not may_be_session_token(token):
            # Expected miss for API keys / PATs / JWTs on the bearer transport.
            return None

        result = classify_session_token_value(raw_value)
        if isinstance(result, SessionRejection):
            record_session_rejection(result)
            return None
        if result.sub is None:
            return None
        # A workspace credential or signed anonymous cookie can select a
        # different workspace from the session cookie on the same request.
        if MULTI_TENANT and (
            result.tenant_id is None or result.tenant_id != get_optional_tenant_id()
        ):
            return None

        try:
            parsed_id = user_manager.parse_id(result.sub)
            return await user_manager.get(parsed_id)
        except (exceptions.UserNotExists, exceptions.InvalidID):
            return None

    async def destroy_token(self, token: str, user: User) -> None:
        """
        Overwrites the token with a tombstone so other tabs' rejections classify
        as a sign-out rather than an anomalous drop.
        """
        # no-direct-redis: allow session store for AUTH_BACKEND=redis
        redis = await get_async_redis_connection()
        token_key = f"{self.key_prefix}{token}"
        previous_raw_value = await redis.get(token_key)
        await redis.set(
            token_key,
            build_session_tombstone_value(
                previous_raw_value, fallback_user_id=str(user.id)
            ),
            ex=SESSION_TOKEN_GRACE_PERIOD_SECONDS,
        )
        await cast(
            Awaitable[int],
            redis.srem(f"{REDIS_USER_SESSIONS_KEY_PREFIX}{user.id}", token),
        )

    async def refresh_token(self, token: Optional[str], user: User) -> str:
        """Refreshes a token by extending its expiration time in Redis."""
        if token is None:
            # If no token provided, create a new one
            return await self.write_token(user)

        # no-direct-redis: allow session store for AUTH_BACKEND=redis
        redis = await get_async_redis_connection()
        token_key = f"{self.key_prefix}{token}"

        # WATCH makes the extend fail if a revoke/logout tombstone lands
        # between the read and the write, so a revoked session is never revived.
        for _ in range(_REFRESH_WATCH_ATTEMPTS):
            async with redis.pipeline(transaction=True) as pipe:
                await pipe.watch(token_key)
                raw_value = await pipe.get(token_key)
                result = classify_session_token_value(raw_value)
                if isinstance(result, SessionRejection) or result.sub is None:
                    # Never extend or replace a revoked, expired or unknown
                    # session.
                    if isinstance(result, SessionRejection):
                        record_session_rejection(result)
                    raise build_session_rejection_error() or OnyxError(
                        OnyxErrorCode.UNAUTHENTICATED
                    )

                # Extend the logical expiry; keep the original issue time.
                now = datetime.now(timezone.utc)
                pipe.multi()
                pipe.set(
                    token_key,
                    build_session_token_value(
                        user_id=result.sub,
                        tenant_id=result.tenant_id,
                        issued_at=result.issued_at or now,
                        expires_at=compute_session_expires_at(
                            now, self.lifetime_seconds
                        ),
                    ),
                    ex=physical_session_ttl_seconds(self.lifetime_seconds),
                )
                try:
                    await pipe.execute()
                except WatchError:
                    continue
            await self._index_session(result.sub, token)
            return token

        # Persistent contention: leave the session as it is.
        return token


class RefreshableDatabaseStrategy(DatabaseStrategy[User, uuid.UUID, AccessToken]):
    """Database strategy with token refreshing capabilities."""

    def __init__(
        self,
        access_token_db: AccessTokenDatabase[AccessToken],
        lifetime_seconds: Optional[int] = None,
    ):
        super().__init__(access_token_db, lifetime_seconds)
        self._access_token_db = access_token_db

    async def refresh_token(self, token: Optional[str], user: User) -> str:
        """Refresh a token by updating its expiration time in the database."""
        if token is None:
            return await self.write_token(user)

        # Find the token in database
        access_token = await self._access_token_db.get_by_token(token)

        if access_token is None:
            # Deleted by logout or revocation; never mint a replacement.
            raise OnyxError(OnyxErrorCode.SESSION_TERMINATED)

        # Update expiration time
        new_expires = datetime.now(timezone.utc) + timedelta(
            seconds=float(self.lifetime_seconds or SESSION_EXPIRE_TIME_SECONDS)
        )
        await self._access_token_db.update(access_token, {"expires": new_expires})

        return token


class SingleTenantJWTStrategy(JWTStrategy[User, uuid.UUID]):
    """Stateless JWT strategy for single-tenant deployments.

    Tokens are self-contained and verified via signature — no Redis or DB
    lookup required per request. An ``iat`` claim is embedded so that
    downstream code can determine when the token was created without
    querying an external store.

    Refresh is implemented by issuing a brand-new JWT (the old one remains
    valid until its natural expiry).  ``destroy_token`` is a no-op because
    JWTs cannot be server-side invalidated.
    """

    def __init__(
        self,
        secret: SecretType,
        lifetime_seconds: int | None = SESSION_EXPIRE_TIME_SECONDS,
        token_audience: list[str] | None = None,
        algorithm: str = "HS256",
        public_key: SecretType | None = None,
    ):
        super().__init__(
            secret=secret,
            lifetime_seconds=lifetime_seconds,
            token_audience=token_audience or ["fastapi-users:auth"],
            algorithm=algorithm,
            public_key=public_key,
        )

    def get_session_id(self, token: str, user: User) -> str | None:
        try:
            data = decode_jwt(
                token,
                self.decode_key,
                self.token_audience,
                algorithms=[self.algorithm],
            )
        except jwt.PyJWTError:
            return None
        if data.get("sub") != str(user.id):
            return None

        sid = data.get("sid")
        if isinstance(sid, str) and sid:
            return sid
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    async def write_token(self, user: User, session_id: str | None = None) -> str:
        data: dict[str, Any] = {
            "sub": str(user.id),
            "aud": self.token_audience,
            "iat": int(datetime.now(timezone.utc).timestamp()),
            "sid": session_id or secrets.token_urlsafe(32),
        }
        return generate_jwt(
            data, self.encode_key, self.lifetime_seconds, algorithm=self.algorithm
        )

    async def destroy_token(self, token: str, user: User) -> None:  # noqa: ARG002
        # JWTs are stateless — nothing to invalidate server-side.
        # NOTE: a compromise that makes JWT auth stateful but revocable
        # is to include a token_version claim in the JWT payload. The token_version
        # is incremented whenever the user logs out (or gets login revoked). Whenever
        # the JWT is used, it is only valid if the token_version claim is the same as the one
        # in the db. If not, the JWT is invalid and the user needs to login again.
        return

    async def refresh_token(
        self,
        token: Optional[str],
        user: User,
    ) -> str:
        """Issue a fresh JWT with a new expiry."""
        session_id = self.get_session_id(token, user) if token else None
        return await self.write_token(user, session_id)


def get_redis_strategy() -> TenantAwareRedisStrategy:
    return TenantAwareRedisStrategy()


def _get_request_redis_strategy(
    user_manager: UserManager = Depends(get_user_manager),
) -> TenantAwareRedisStrategy:
    return TenantAwareRedisStrategy(login_tenant=user_manager.session_tenant)


def get_database_strategy(
    access_token_db: AccessTokenDatabase[AccessToken] = Depends(get_access_token_db),
) -> RefreshableDatabaseStrategy:
    return RefreshableDatabaseStrategy(
        access_token_db, lifetime_seconds=SESSION_EXPIRE_TIME_SECONDS
    )


def get_jwt_strategy() -> SingleTenantJWTStrategy:
    return SingleTenantJWTStrategy(
        secret=USER_AUTH_SECRET,
        lifetime_seconds=SESSION_EXPIRE_TIME_SECONDS,
    )


if AUTH_BACKEND == AuthBackend.JWT:
    if MULTI_TENANT:
        raise ValueError(
            "JWT auth backend is only supported for single-tenant, self-hosted deployments. Use 'redis' or 'postgres' instead."
        )
    if not USER_AUTH_SECRET:
        raise ValueError("USER_AUTH_SECRET is required for JWT auth backend.")

if AUTH_BACKEND == AuthBackend.REDIS:
    auth_backend = AuthenticationBackend(
        name="redis",
        transport=cookie_transport,
        get_strategy=_get_request_redis_strategy,
    )
elif AUTH_BACKEND == AuthBackend.POSTGRES:
    auth_backend = AuthenticationBackend(
        name="postgres", transport=cookie_transport, get_strategy=get_database_strategy
    )
elif AUTH_BACKEND == AuthBackend.JWT:
    auth_backend = AuthenticationBackend(
        name="jwt", transport=cookie_transport, get_strategy=get_jwt_strategy
    )
else:
    raise ValueError(f"Invalid auth backend: {AUTH_BACKEND}")

# Second backend for native mobile clients: same strategy (so it mints/reads
# the exact same stateful session token as the cookie backend), but delivered
# as a Bearer token. fastapi-users namespaces router names by backend name
# (`auth:mobile-bearer.*`), so the mobile login/refresh/logout routers never
# collide with the cookie backend's routes.
mobile_auth_backend = AuthenticationBackend(
    name="mobile-bearer",
    transport=bearer_transport,
    get_strategy=auth_backend.get_strategy,
)


class FastAPIUserWithRefreshRouter(FastAPIUsers[models.UP, models.ID]):
    def get_refresh_router(
        self,
        backend: AuthenticationBackend,
        requires_verification: bool = REQUIRE_EMAIL_VERIFICATION,
    ) -> APIRouter:
        """
        Provide a router for session token refreshing.
        """
        # Import the oauth_refresher here to avoid circular imports
        from onyx.auth.oauth_refresher import check_and_refresh_oauth_tokens

        router = APIRouter()

        # Authenticate only via this router's own transport. Otherwise a
        # same-origin script could send the HttpOnly cookie to the bearer
        # router and read the session token from the response body.
        get_current_user_token = self.authenticator.current_user_token(
            active=True,
            verified=requires_verification,
            get_enabled_backends=lambda: [backend],
        )

        refresh_responses: OpenAPIResponseType = {
            # http-exception: allow OpenAPI response key, not a raised error
            status.HTTP_401_UNAUTHORIZED: {
                "description": "Missing token or inactive user."
            },
            **backend.transport.get_openapi_login_responses_success(),
        }

        @router.post(
            "/refresh", name=f"auth:{backend.name}.refresh", responses=refresh_responses
        )
        async def refresh(
            user_token: Tuple[models.UP, str] = Depends(get_current_user_token),
            strategy: Strategy[models.UP, models.ID] = Depends(backend.get_strategy),
            user_manager: BaseUserManager[models.UP, models.ID] = Depends(
                get_user_manager
            ),
            db_session: AsyncSession = Depends(get_auth_session),
        ) -> Response:
            try:
                user, token = user_token
                logger.info("Processing token refresh request for user %s", user.email)

                # Check if user has OAuth accounts that need refreshing
                await check_and_refresh_oauth_tokens(
                    user=cast(User, user),
                    db_session=db_session,
                    user_manager=cast(Any, user_manager),
                )

                # Check if strategy supports refreshing
                supports_refresh = hasattr(strategy, "refresh_token") and callable(
                    getattr(strategy, "refresh_token")  # noqa: B009  # ods: ignore[getattr]
                )

                if supports_refresh:
                    try:
                        refresh_method = getattr(strategy, "refresh_token")  # noqa: B009  # ods: ignore[getattr]
                        new_token = await refresh_method(token, user)
                        logger.info(
                            "Successfully refreshed session token for user %s",
                            user.email,
                        )
                        return await backend.transport.get_login_response(new_token)
                    except OnyxError:
                        raise
                    except Exception as e:
                        # No logout/login fallback: it could mint a session
                        # after a concurrent revoke. The client logs in again.
                        logger.error("Error refreshing session token: %s", str(e))
                        raise OnyxError(OnyxErrorCode.SESSION_TERMINATED)

                # Fallback: logout and login again
                logger.info(
                    "Strategy doesn't support refresh - using logout/login flow"
                )
                await backend.logout(strategy, user, token)
                return await backend.login(strategy, user)
            except OnyxError:
                raise
            except Exception as e:
                logger.error("Unexpected error in refresh endpoint: %s", str(e))
                raise OnyxError(
                    OnyxErrorCode.BAD_REQUEST, f"Token refresh failed: {str(e)}"
                )

        return router


fastapi_users = FastAPIUserWithRefreshRouter[User, uuid.UUID](
    get_user_manager, [auth_backend, mobile_auth_backend]
)


# NOTE: verified=REQUIRE_EMAIL_VERIFICATION is not used here since we
# take care of that in `double_check_user` ourself. This is needed, since
# we want the /me endpoint to still return a user even if they are not
# yet verified, so that the frontend knows they exist
optional_fastapi_current_user = fastapi_users.authenticator.current_user_token(
    active=True, optional=True
)


_JWT_EMAIL_CLAIM_KEYS = ("email", "preferred_username", "upn")


def _extract_email_from_jwt(payload: dict[str, Any]) -> str | None:
    """Return the best-effort email/username from a decoded JWT payload."""
    for key in _JWT_EMAIL_CLAIM_KEYS:
        value = payload.get(key)
        if isinstance(value, str) and value:
            try:
                email_info = validate_email(value, check_deliverability=False)
            except EmailNotValidError:
                continue
            normalized_email = email_info.normalized or email_info.email
            return normalized_email.lower()
    return None


async def _sync_jwt_oidc_expiry(
    user_manager: UserManager, user: User, payload: dict[str, Any]
) -> None:
    if get_security_settings().track_external_idp_expiry:
        expires_at = payload.get("exp")
        if expires_at is None:
            return
        try:
            expiry_timestamp = int(expires_at)
        except (TypeError, ValueError):
            logger.warning("Invalid exp claim on JWT for user %s", user.email)
            return

        oidc_expiry = datetime.fromtimestamp(expiry_timestamp, tz=timezone.utc)
        if user.oidc_expiry == oidc_expiry:
            return

        await user_manager.user_db.update(user, {"oidc_expiry": oidc_expiry})
        user.oidc_expiry = oidc_expiry
        return

    if user.oidc_expiry is not None:
        await user_manager.user_db.update(user, {"oidc_expiry": None})
        user.oidc_expiry = None  # ty: ignore[invalid-assignment]


async def _get_or_create_user_from_jwt(
    payload: dict[str, Any],
    request: Request,
    async_db_session: AsyncSession,
) -> User | None:
    email = _extract_email_from_jwt(payload)
    if email is None:
        logger.warning(
            "JWT token decoded successfully but no email claim found; skipping auth"
        )
        return None

    # Enforce the same allowlist/domain policies as other auth flows
    verify_email_is_invited(email)
    verify_email_domain(
        email,
        valid_email_domains=get_security_settings().valid_email_domains,
    )

    user_db: SQLAlchemyUserDatabase[User, uuid.UUID] = SQLAlchemyUserDatabase(
        async_db_session, User, OAuthAccount
    )
    user_manager = UserManager(user_db)

    try:
        user = await user_manager.get_by_email(email)
        if not user.is_active:
            logger.warning("Inactive user %s attempted JWT login; skipping", email)
            return None
        if not user.account_type.is_web_login():
            raise exceptions.UserNotExists()
    except exceptions.UserNotExists:
        logger.info("Provisioning user %s from JWT login", email)
        try:
            user = await user_manager.create(
                UserCreate(
                    email=email,
                    password=generate_password(),
                    is_verified=True,
                ),
                request=request,
            )
        except exceptions.UserAlreadyExists:
            user = await user_manager.get_by_email(email)
            if not user.is_active:
                logger.warning(
                    "Inactive user %s attempted JWT login during provisioning race; skipping",
                    email,
                )
                return None
            if not user.account_type.is_web_login():
                logger.warning(
                    "Non-web-login user %s attempted JWT login during provisioning race; skipping",
                    email,
                )
                return None

    user = await user_manager.claim_unverified_account(user)
    await _sync_jwt_oidc_expiry(user_manager, user, payload)
    await _record_jwt_sign_in(async_db_session, user)
    return user


# A JWT authenticates each request. The row shows the day of last use, so
# each API process writes it one time a day for a user.
_JWT_SIGN_IN_RECORD_INTERVAL = timedelta(days=1)
_jwt_sign_in_recorded_at: dict[uuid.UUID, datetime] = {}


async def _record_jwt_sign_in(async_db_session: AsyncSession, user: User) -> None:
    now = datetime.now(timezone.utc)
    recorded_at = _jwt_sign_in_recorded_at.get(user.id)
    if recorded_at is not None and now - recorded_at < _JWT_SIGN_IN_RECORD_INTERVAL:
        return
    await record_sign_in_method(async_db_session, user.id, SignInMethodKind.JWT)
    _jwt_sign_in_recorded_at[user.id] = now


async def _check_for_saml_and_jwt(
    request: Request,
    user: User | None,
    async_db_session: AsyncSession,
) -> User | None:
    # If user is None, check for JWT in Authorization header
    if user is None and get_security_settings().jwt_public_key_url is not None:
        auth_header = request.headers.get("Authorization")
        if auth_header and auth_header.startswith("Bearer "):
            token = auth_header[len("Bearer ") :].strip()
            payload = await verify_jwt_token(token)
            if payload is not None:
                user = await _get_or_create_user_from_jwt(
                    payload, request, async_db_session
                )
                if user is not None:
                    request.state.usage_credential = UsageCredentialIdentity(
                        UsageCredentialType.JWT
                    )

    return user


async def _maybe_refresh_oauth_tokens(
    user: User,
    async_db_session: AsyncSession,
    user_manager: BaseUserManager[User, uuid.UUID],
) -> None:
    """Best-effort refresh of any near-expiry OAuth access tokens.

    PT_OAUTH MCP tools and any custom HTTP tool with bearer pass-through forward
    `user.live_oauth_token` directly to the upstream service. The
    web client's /auth/refresh ticker (``useTokenRefresh`` in
    `web/src/lib/auth/hooks.ts`) only fires for visible tabs, so without this
    hook the stored access_token could rot at the IdP's lifetime (~1 h on
    Microsoft Entra default) and downstream calls would 401 until the user signs
    out and back in.

    Refreshing here on every authenticated request is cheap — the underlying
    `check_and_refresh_oauth_tokens` short-circuits when no account is within
    the 5-minute renewal buffer. Failures log and return, so a misconfigured IdP
    can never break authentication of an otherwise-valid request.
    """
    # Local import mirrors the pattern at `get_refresh_router` to keep the auth
    # module's load order resilient.
    from onyx.auth.oauth_refresher import check_and_refresh_oauth_tokens

    try:
        await check_and_refresh_oauth_tokens(
            user=user,
            db_session=async_db_session,
            user_manager=cast(Any, user_manager),
        )
    except Exception:
        logger.exception(
            "Failed to opportunistically refresh OAuth tokens for %s",
            user.email,
        )


def scope_exempt() -> None:
    """Marker dependency: tags a route reachable by any scoped PAT."""


scope_exempt._is_scope_exempt = True  # ty: ignore[unresolved-attribute]


def _scoped_pat_permitted_on_route(
    token_scopes: list[Permission] | None, route: BaseRoute | None
) -> bool:
    """Whether a scoped PAT may proceed on this route (fail-closed)."""
    if token_scopes is None:
        return True
    if not isinstance(route, APIRoute):
        return False
    return any(
        getattr(  # ods: ignore[getattr]
            dependency.call, "_is_require_permission", False
        )
        or getattr(dependency.call, "_is_scope_exempt", False)  # ods: ignore[getattr]
        for dependency in route.dependant.dependencies
    )


async def _resolve_optional_user(
    request: Request,
    async_db_session: AsyncSession,
    user: User | None,
    user_manager: BaseUserManager[User, uuid.UUID],
) -> User | None:
    mcp_token = extract_oauth_provider_bearer(request)
    if mcp_token is not None:
        mcp_user = await authenticate_oauth_provider_request(
            request, async_db_session, mcp_token
        )
        await _maybe_refresh_oauth_tokens(mcp_user, async_db_session, user_manager)
        return mcp_user

    if user is not None:
        request.state.usage_credential = UsageCredentialIdentity(
            UsageCredentialType.SESSION
        )

    if user := await _check_for_saml_and_jwt(request, user, async_db_session):
        # If user is already set, _check_for_saml_and_jwt returns the same user object
        await _maybe_refresh_oauth_tokens(user, async_db_session, user_manager)
        return user

    try:
        if hashed_pat := get_hashed_pat_from_request(request):
            pat = await resolve_pat(hashed_pat, async_db_session)
            if pat is not None:
                user = pat.user
                # Expose the token's scopes so require_permission can cap the
                # request to them.
                request.state.token_scopes = pat.scopes
                request.state.usage_credential = UsageCredentialIdentity(
                    UsageCredentialType.PAT,
                    str(pat.pat_id),
                    pat.pat_name,
                    pat.pat_display,
                )
        elif hashed_api_key := await get_hashed_api_key_from_request(request):
            api_key = await fetch_api_key_auth_result(hashed_api_key, async_db_session)
            # Deactivating a service account revokes its key, as for PATs.
            if api_key is not None and api_key.user.is_active:
                user = api_key.user
                request.state.usage_credential = UsageCredentialIdentity(
                    UsageCredentialType.API_KEY,
                    str(api_key.api_key_id),
                    api_key.api_key_name,
                    api_key.api_key_display,
                )
                request.state.discord_bot_api_key = api_key.is_discord_bot
                # A key restricted to agents is a chat key: like a PAT scoped
                # to chat, it reaches only the routes that chat permits.
                if api_key.restrict_personas:
                    request.state.token_scopes = [Permission.WRITE_CHAT]
    except ValueError:
        logger.warning("Issue with validating authentication token")
        return None

    # Fail-closed: a scoped PAT may only reach routes guarded by a
    # require_permission its scopes can satisfy (see require_permission).
    if not _scoped_pat_permitted_on_route(
        getattr(request.state, "token_scopes", None),  # ods: ignore[getattr]
        request.scope.get("route"),
    ):
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "This token's scopes do not permit this endpoint.",
        )

    if user is not None:
        await _maybe_refresh_oauth_tokens(user, async_db_session, user_manager)
    return user


async def optional_user(
    request: Request,
    async_db_session: AsyncSession = Depends(get_auth_session),
    user_token: tuple[User | None, str | None] = Depends(optional_fastapi_current_user),
    user_manager: BaseUserManager[User, uuid.UUID] = Depends(get_user_manager),
) -> AsyncGenerator[User | None, None]:
    if get_optional_tenant_id() is None:
        yield None
        return
    user, token = user_token
    if user is not None and token is not None:
        request.state.authenticated_session_token = token
    user = await _resolve_optional_user(
        request,
        async_db_session,
        user,
        user_manager,
    )
    # End the auth read transaction here so its DB connection is not held for
    # the whole turn: FastAPI closes this session only after the response
    # finishes, and streaming chat responses can run for minutes.
    # is_active is False when a best-effort write above (e.g. the OAuth token
    # refresh) failed and left the transaction needing rollback. Auth must not
    # fail on that, so leave that cleanup — and any commit failure here — to
    # the dependency teardown.
    if (
        async_db_session.in_transaction()
        and async_db_session.is_active
        and not (
            async_db_session.new or async_db_session.dirty or async_db_session.deleted
        )
    ):
        try:
            await async_db_session.commit()
        except Exception:
            logger.warning(
                "Early release of the auth DB connection failed; "
                "it is released at request teardown instead.",
                exc_info=True,
            )
    token = CURRENT_USER_ID_CONTEXTVAR.set(str(user.id) if user is not None else None)
    credential_token = CURRENT_USAGE_CREDENTIAL_CONTEXTVAR.set(
        getattr(request.state, "usage_credential", None)  # ods: ignore[getattr]
    )
    try:
        yield user
    finally:
        CURRENT_USAGE_CREDENTIAL_CONTEXTVAR.reset(credential_token)
        CURRENT_USER_ID_CONTEXTVAR.reset(token)


def get_anonymous_user() -> User:
    """Create anonymous user object."""
    user = User(
        id=uuid.UUID(ANONYMOUS_USER_UUID),
        email=ANONYMOUS_USER_EMAIL,
        hashed_password="",
        is_active=True,
        is_verified=True,
        is_superuser=False,
        account_type=AccountType.ANONYMOUS,
        # permission-assignment: allow the anonymous user is never saved
        effective_permissions=[Permission.BASIC_ACCESS.value],
        # permission-assignment: allow the anonymous user is never saved
        is_group_manager=False,
    )
    return user


async def double_check_user(
    user: User | None,
    include_expired: bool = False,
    allow_anonymous_access: bool = False,
) -> User:
    if user is not None:
        # If user attempted to authenticate, verify them, do not default
        # to anonymous access if it fails.
        if user_needs_to_be_verified() and not user.is_verified:
            raise BasicAuthenticationError(
                detail="Access denied. User is not verified.",
            )

        if (
            user.oidc_expiry
            and user.oidc_expiry < datetime.now(timezone.utc)
            and not include_expired
        ):
            raise BasicAuthenticationError(
                detail="Access denied. User's OIDC token has expired.",
            )

        return user

    if allow_anonymous_access:
        return get_anonymous_user()

    session_rejection_error = build_session_rejection_error()
    if session_rejection_error is not None:
        raise session_rejection_error

    raise BasicAuthenticationError(
        detail="Access denied. User is not authenticated.",
    )


async def current_user_with_expired_token(
    user: User | None = Depends(optional_user),
) -> User:
    return await double_check_user(user, include_expired=True)


async def current_limited_user(
    user: User | None = Depends(optional_user),
) -> User:
    return await double_check_user(user)


async def current_chat_accessible_user(
    response: Response,
    user: User | None = Depends(optional_user),
) -> AsyncGenerator[User, None]:
    """
    Endpoints that return their own ``Response`` (streaming) do not carry the
    unrecognized-cookie clear; ``/me`` on the next page load clears it.
    """
    if user is None:
        clear_unrecognized_session_cookie(response)
    user = await double_check_user(
        user,
        allow_anonymous_access=anonymous_user_enabled(
            tenant_id=get_optional_tenant_id()
        ),
    )
    token = CURRENT_USER_ID_CONTEXTVAR.set(str(user.id))
    try:
        yield user
    finally:
        CURRENT_USER_ID_CONTEXTVAR.reset(token)


async def current_user(
    user: User | None = Depends(optional_user),
) -> User:
    user = await double_check_user(user)

    if is_limited_user(user):
        raise BasicAuthenticationError(
            detail="Access denied. User has limited permissions.",
        )
    return user


async def _get_user_from_token_data(token_data: dict) -> User | None:
    """Shared logic: token data dict → User object.

    Args:
        token_data: Decoded token data containing 'sub' (user ID).

    Returns:
        User object if found and active, None otherwise.
    """
    user_id = token_data.get("sub")
    if not user_id:
        return None

    try:
        user_uuid = uuid.UUID(user_id)
    except ValueError:
        return None

    async with get_async_session_context_manager() as async_db_session:
        user = await get_user_from_async_session(async_db_session, user_uuid)
        if user is None or not user.is_active:
            return None
        return user


_LOOPBACK_HOSTNAMES = frozenset({"localhost", "127.0.0.1", "::1"})


def is_same_origin(actual: str, expected: str) -> bool:
    """Compare two origins for the WebSocket CSWSH check.

    Scheme and hostname must match exactly.  Port must also match, except
    when the hostname is a loopback address (localhost / 127.0.0.1 / ::1),
    where port is ignored.  On loopback, all ports belong to the same
    operator, so port differences carry no security significance — the
    CSWSH threat is remote origins, not local ones.
    """
    # The actual origin is attacker-controlled. Accessing hostname/port raises
    # ValueError on malformed input (bad port, invalid IPv6); read that as a
    # mismatch rather than letting the handshake 500.
    try:
        a = urlparse(actual.rstrip("/"))
        e = urlparse(expected.rstrip("/"))

        if a.scheme != e.scheme or a.hostname != e.hostname:
            return False

        if a.hostname in _LOOPBACK_HOSTNAMES:
            return True

        actual_port = a.port or (443 if a.scheme == "https" else 80)
        expected_port = e.port or (443 if e.scheme == "https" else 80)

        return actual_port == expected_port
    except ValueError:
        return False


def _check_websocket_origin(websocket: WebSocket) -> None:
    """CSWSH guard: WebSockets are exempt from the same-origin policy and
    cookie auth is attached automatically. Browsers always send Origin on
    WebSocket upgrades, so a missing header is rejected too."""
    origin = websocket.headers.get("origin")
    if not origin:
        logger.warning("WS auth: missing Origin header")
        raise WebSocketException(code=1008)
    if not is_same_origin(origin, WEB_DOMAIN):
        logger.warning(
            "WS auth: origin mismatch. Expected %s, got %s", WEB_DOMAIN, origin
        )
        raise WebSocketException(code=1008)


def _websocket_tenant_id(token_data: dict | None) -> str | None:
    """Tenant a websocket connection runs against, from its auth token data.

    The tenant middleware only runs for HTTP requests, so every websocket auth
    dependency resolves the tenant itself and keeps the contextvar set for the
    connection's lifetime. Returns None when the token names no usable tenant.
    """
    if not MULTI_TENANT:
        # Single-tenant deployments always run on the default schema.
        return POSTGRES_DEFAULT_SCHEMA
    if token_data is None:
        return None
    tenant_id = token_data.get("tenant_id")
    if not isinstance(tenant_id, str) or not is_workspace_id(tenant_id):
        return None
    return tenant_id


async def current_user_from_websocket(
    websocket: WebSocket,
    token: str = Query(..., description="WebSocket authentication token"),
) -> AsyncGenerator[User, None]:
    """
    WebSocket authentication dependency using query parameter.

    Validates the WS token from query param and yields the User.
    Raises WebSocketException if authentication fails.

    The token must be obtained from POST /voice/ws-token before connecting.
    Tokens are single-use and expire after 60 seconds.

    Usage:
        1. POST /voice/ws-token -> {"token": "xxx"}
        2. Connect to ws://host/path?token=xxx

    This applies the same auth checks as current_user() for HTTP endpoints.
    """
    _check_websocket_origin(websocket)

    # Validate WS token in Redis (single-use, deleted after retrieval)
    try:
        token_data = await retrieve_ws_token_data(token)
    except Exception as e:
        logger.error("WS auth: error during token validation: %s", e)
        raise WebSocketException(code=1008) from e
    if token_data is None:
        logger.warning("WS auth: invalid or expired websocket token")
        raise WebSocketException(code=1008)

    token_tenant_id = _websocket_tenant_id(token_data)
    if token_tenant_id is None:
        logger.warning("WS auth: token missing tenant_id")
        raise WebSocketException(code=1008)

    tenant_context_token = CURRENT_TENANT_ID_CONTEXTVAR.set(token_tenant_id)
    try:
        user = await _get_user_from_token_data(token_data)
        if user is None:
            logger.warning("WS auth: user not found for id=%s", token_data.get("sub"))
            raise WebSocketException(code=1008)

        try:
            user = await double_check_user(user)
        except BasicAuthenticationError as e:
            raise WebSocketException(code=1008) from e

        if is_limited_user(user):
            logger.warning("WS auth: user %s is limited", user.email)
            raise WebSocketException(code=1008)

        logger.debug("WS auth: authenticated %s", user.email)
        user_context_token = CURRENT_USER_ID_CONTEXTVAR.set(str(user.id))
        try:
            yield user
        finally:
            CURRENT_USER_ID_CONTEXTVAR.reset(user_context_token)
    finally:
        CURRENT_TENANT_ID_CONTEXTVAR.reset(tenant_context_token)


def _cookie_strategy(db_session: AsyncSession) -> Strategy[User, uuid.UUID]:
    """The cookie backend's strategy, with Postgres auth's token store on
    `db_session`."""
    if AUTH_BACKEND == AuthBackend.POSTGRES:
        return get_database_strategy(
            SQLAlchemyAccessTokenDatabase(db_session, AccessToken)
        )
    if AUTH_BACKEND == AuthBackend.REDIS:
        return get_redis_strategy()
    if AUTH_BACKEND == AuthBackend.JWT:
        return get_jwt_strategy()
    raise ValueError(f"Invalid auth backend: {AUTH_BACKEND}")


async def read_websocket_cookie_user(websocket: WebSocket) -> User | None:
    """The active user with basic access whose session the websocket's
    cookie holds, read again from the session store and the database; None
    when the session or the user no longer qualifies. Call it in the
    tenant's scope. A long-lived websocket calls it again to notice a
    logout, a deactivation or a lost permission."""
    token = websocket.cookies.get(FASTAPI_USERS_AUTH_COOKIE_NAME)
    if not token:
        return None
    # Build the user manager and the strategy inside the tenant scope, in a
    # session that closes after the read. As route-level Depends they would
    # open a DB session before the tenant is set and hold it for the
    # websocket's life.
    get_user_db_context = asynccontextmanager(get_user_db)
    get_user_manager_context = asynccontextmanager(get_user_manager)
    async with get_async_session_context_manager() as db_session:
        async with get_user_db_context(db_session) as user_db:
            async with get_user_manager_context(user_db) as user_manager:
                user = await _cookie_strategy(db_session).read_token(
                    token, user_manager
                )

    return await _websocket_user_with_access(user)


async def read_websocket_user_by_id(user_id: uuid.UUID) -> User | None:
    """The active user with basic access, read again from the database; None
    when the user no longer qualifies. Call it in the tenant's scope. For a
    websocket opened with a token and no cookie, where no session can be
    read again."""
    async with get_async_session_context_manager() as db_session:
        user = await get_user_from_async_session(db_session, user_id)
    return await _websocket_user_with_access(user)


async def _websocket_user_with_access(user: User | None) -> User | None:
    if user is None or not user.is_active:
        return None

    try:
        user = await double_check_user(user)
    except BasicAuthenticationError:
        return None

    if Permission.BASIC_ACCESS not in get_effective_permissions(user):
        logger.warning("WS auth: user %s lacks basic access", user.email)
        return None
    return user


async def current_user_from_websocket_cookie(
    websocket: WebSocket,
) -> AsyncGenerator[User, None]:
    """WebSocket authentication dependency using the session cookie.

    For same-origin browser flows where the page's session carries over to a
    websocket (e.g. the chat browser live view). Validates the session cookie
    and yields the User. Raises WebSocketException if authentication fails.
    """
    _check_websocket_origin(websocket)

    token = websocket.cookies.get(FASTAPI_USERS_AUTH_COOKIE_NAME)
    if not token:
        raise WebSocketException(code=1008)

    # The single-tenant session token can be a JWT with no Redis entry, so only
    # consult Redis when the tenant is actually needed. Multi-tenant requires
    # the Redis session backend — the HTTP tenant middleware resolves tenants
    # from the same Redis lookup (see _get_tenant_id_from_request).
    if MULTI_TENANT:
        try:
            token_data = await retrieve_auth_token_data(token)
        except Exception as e:
            logger.error("WS auth: error during token validation: %s", e)
            raise WebSocketException(code=1008) from e
    else:
        token_data = None
    tenant_id = _websocket_tenant_id(token_data)
    if tenant_id is None:
        logger.warning("WS auth: session token missing tenant_id")
        raise WebSocketException(code=1008)

    tenant_context_token = CURRENT_TENANT_ID_CONTEXTVAR.set(tenant_id)
    try:
        user = await read_websocket_cookie_user(websocket)
        if user is None:
            raise WebSocketException(code=1008)

        logger.debug("WS auth: authenticated %s", user.email)
        user_context_token = CURRENT_USER_ID_CONTEXTVAR.set(str(user.id))
        try:
            yield user
        finally:
            CURRENT_USER_ID_CONTEXTVAR.reset(user_context_token)
    finally:
        CURRENT_TENANT_ID_CONTEXTVAR.reset(tenant_context_token)


current_user_from_websocket_cookie._is_websocket_auth_dependency = True  # ty: ignore[unresolved-attribute]


async def current_user_from_websocket_cookie_or_token(
    websocket: WebSocket,
    token: str | None = Query(None, description="WebSocket authentication token"),
) -> AsyncGenerator[User, None]:
    """WebSocket authentication by a one-use `token` from POST /voice/ws-token
    when given, else by the session cookie. A page in a frame that sends no
    cookie on a websocket, such as the Chrome extension's side panel, sends a
    token."""
    users = (
        current_user_from_websocket_cookie(websocket)
        if token is None
        else current_user_from_websocket(websocket, token)
    )
    try:
        yield await anext(users)
    finally:
        # Runs the chosen dependency's cleanup, which resets the contextvars
        await users.aclose()


current_user_from_websocket_cookie_or_token._is_websocket_auth_dependency = True  # ty: ignore[unresolved-attribute]


async def current_user_from_extension_token(
    token: str = Query(..., description="Single-use extension websocket token"),
) -> AsyncGenerator[User, None]:
    """The user of the Onyx Chrome extension's websocket. The extension's
    origin is chrome-extension://, so there is no origin check: the
    single-use token from POST /chat/browser/extension/token, which takes the
    session cookie, is the proof."""
    token_data = await asyncio.to_thread(redeem_extension_token, token)
    if token_data is None:
        raise WebSocketException(code=1008)
    tenant_id = _websocket_tenant_id({"tenant_id": token_data.tenant_id})
    if tenant_id is None:
        raise WebSocketException(code=1008)
    tenant_context_token = CURRENT_TENANT_ID_CONTEXTVAR.set(tenant_id)
    try:
        user = await _get_user_from_token_data({"sub": str(token_data.user_id)})
        if user is None:
            raise WebSocketException(code=1008)
        try:
            user = await double_check_user(user)
        except BasicAuthenticationError as e:
            raise WebSocketException(code=1008) from e
        if is_limited_user(user) or user.is_anonymous:
            raise WebSocketException(code=1008)
        user_context_token = CURRENT_USER_ID_CONTEXTVAR.set(str(user.id))
        try:
            yield user
        finally:
            CURRENT_USER_ID_CONTEXTVAR.reset(user_context_token)
    finally:
        CURRENT_TENANT_ID_CONTEXTVAR.reset(tenant_context_token)


current_user_from_extension_token._is_websocket_auth_dependency = True  # ty: ignore[unresolved-attribute]


def get_default_admin_user_emails_() -> list[str]:
    # No default seeding available for Onyx MIT
    return []


STATE_TOKEN_AUDIENCE = "fastapi-users:oauth-state"
STATE_TOKEN_LIFETIME_SECONDS = 3600
CSRF_TOKEN_KEY = "csrftoken"
CSRF_TOKEN_COOKIE_NAME = "fastapiusersoauthcsrf"
PKCE_COOKIE_NAME_PREFIX = "fastapiusersoauthpkce"


class OAuth2AuthorizeResponse(BaseModel):
    authorization_url: str


# Signed-state key the web callback route reads to show the progress page.
PROGRESS_PAGE_STATE_KEY = "progress_page"


def generate_state_token(
    data: Dict[str, Any],
    secret: SecretType,
    lifetime_seconds: int = STATE_TOKEN_LIFETIME_SECONDS,
) -> str:
    data["aud"] = STATE_TOKEN_AUDIENCE

    return generate_jwt(data, secret, lifetime_seconds)


def generate_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def get_pkce_cookie_name(state: str) -> str:
    state_hash = hashlib.sha256(state.encode("utf-8")).hexdigest()
    return f"{PKCE_COOKIE_NAME_PREFIX}_{state_hash}"


def decode_and_validate_oauth_state(
    *,
    request: Request,
    state_value: str,
    state_secret: SecretType,
    csrf_token_cookie_name: str = CSRF_TOKEN_COOKIE_NAME,
    expected_provider_name: str | None = None,
) -> Dict[str, Any]:
    """Decode the signed OAuth state and enforce the CSRF double-submit.
    Optionally bind the flow to a provider so a state minted for one provider
    cannot be replayed on another provider's callback."""
    try:
        state_data = decode_jwt(state_value, state_secret, [STATE_TOKEN_AUDIENCE])
    except jwt.DecodeError:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR, ErrorCode.ACCESS_TOKEN_DECODE_ERROR
        )
    except jwt.ExpiredSignatureError:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR, ErrorCode.ACCESS_TOKEN_ALREADY_EXPIRED
        )
    except jwt.PyJWTError:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR, ErrorCode.ACCESS_TOKEN_DECODE_ERROR
        )

    cookie_csrf_token = request.cookies.get(csrf_token_cookie_name)
    state_csrf_token = state_data.get(CSRF_TOKEN_KEY)
    if (
        not cookie_csrf_token
        or not state_csrf_token
        or not secrets.compare_digest(cookie_csrf_token, state_csrf_token)
    ):
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, ErrorCode.OAUTH_INVALID_STATE)

    if (
        expected_provider_name is not None
        and state_data.get("provider_name") != expected_provider_name
    ):
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, ErrorCode.OAUTH_INVALID_STATE)

    return state_data


async def apply_default_password_lockdown_on_sso_login(user: User) -> None:
    """Run after a successful sign-in through an SSO provider. Never raises:
    a failure leaves password login on and must not fail the sign-in."""
    if not has_global_permission(user, Permission.FULL_ADMIN_PANEL_ACCESS):
        return
    try:
        await asyncio.to_thread(apply_default_password_lockdown, actor_from_user(user))
    except Exception:
        logger.exception("Default password lockdown failed, password login stays on")


async def complete_login_flow(
    *,
    oauth_client: BaseOAuth2[Any],
    token: OAuth2Token,
    state_data: Dict[str, str],
    request: Request,
    user_manager: BaseUserManager[models.UP, models.ID],
    backend: AuthenticationBackend,
    strategy: Strategy[models.UP, models.ID],
    associate_by_email: bool,
    is_verified_by_default: bool,
    allowed_email_domains_override: Sequence[str] | None = None,
    enforce_verified_domain: bool = False,
    sso_provider_id: int | None = None,
) -> RedirectResponse:
    """Shared post-token OAuth/OIDC login: read the verified identity, create or
    authenticate the user, and return a web or mobile redirect.

    Runs inside whatever tenant context the caller set. An SSO login pins its
    workspace via SESSION_TENANT_OVERRIDE_CONTEXTVAR, which keeps a pinned login
    inside that one workspace: session issuance and the post-register hook read
    the same override rather than re-deriving a workspace from the address, which
    a first-time member does not yet answer to.
    """
    # Convert a failed or unverified userinfo fetch into a controlled login
    # rejection. OnyxError has a global handler, GetIdEmailError would 500.
    try:
        account_id, account_email = await oauth_client.get_id_email(
            token["access_token"]
        )
    except GetIdEmailError as e:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "Could not retrieve a verified identity from the SSO provider",
        ) from e

    if account_email is None:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            ErrorCode.OAUTH_NOT_AVAILABLE_EMAIL,
        )

    next_url = sanitize_next_url(state_data.get("next_url"))
    referral_source = state_data.get("referral_source", None)
    # Drives the new_team redirect below. Resolving differently from the login
    # itself would greet a returning user as a brand new signup.
    tenant_id = (
        SESSION_TENANT_OVERRIDE_CONTEXTVAR.get()
        or fetch_ee_implementation_or_noop(
            "onyx.db.user_tenant_mapping", "resolve_tenant_id", None
        )(account_email, oauth_client.name, account_id)
    )

    request.state.referral_source = referral_source

    # Snapshot the raw IdP claims for directory-profile enrichment and the admin
    # "OAuth Test" page. The subject-resolved tenant keeps capture working after
    # an IdP rename. Never raises, no-op unless IDP_PROFILE_ENRICHMENT_ENABLED.
    await capture_oauth_login_claims(
        oauth_client, account_email, token, tenant_id=tenant_id
    )

    try:
        user = await user_manager.oauth_callback(  # ty: ignore[invalid-argument-type]
            oauth_client.name,
            token["access_token"],
            account_id,
            account_email,
            token.get("expires_at"),
            token.get("refresh_token"),
            request,
            associate_by_email=associate_by_email,
            is_verified_by_default=is_verified_by_default,
            allowed_email_domains_override=allowed_email_domains_override,  # ty: ignore[unknown-argument]
            enforce_verified_domain=enforce_verified_domain,  # ty: ignore[unknown-argument]
            sso_provider_id=sso_provider_id,  # ty: ignore[unknown-argument]
            # Playground: the sign-up page put the choice into the signed state.
            start_new_team=state_data.get("start_new_team") == "true",  # ty: ignore[unknown-argument]
        )
    except UserAlreadyExists:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            ErrorCode.OAUTH_USER_ALREADY_EXISTS,
        )

    if not user.is_active:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            ErrorCode.LOGIN_BAD_CREDENTIALS,
        )

    if sso_provider_id is not None:
        await apply_default_password_lockdown_on_sso_login(user)

    # Mobile SSO returns a one-time PKCE code over a deep link instead of a web
    # session cookie. Gated on the signed-state marker so only mobile clients
    # take this early return.
    if is_mobile_sso(state_data):
        redirect_response = await complete_mobile_sso(user, state_data, strategy)
        # Call on_after_login on the mobile early-return so login analytics and
        # audit still fire. No web response, so its anon-cookie cleanup no-ops.
        await user_manager.on_after_login(user, request)
        return redirect_response

    response = await backend.login(strategy, user)
    await user_manager.on_after_login(user, request, response)

    if tenant_id is None:
        redirect_destination = add_url_params(next_url, {"new_team": "true"})
        redirect_response = RedirectResponse(redirect_destination, status_code=302)
    else:
        redirect_response = RedirectResponse(next_url, status_code=302)

    # Carry auth headers onto the redirect. Set-Cookie may repeat, so append each
    # rather than assign, which would collapse them.
    for header_name, header_value in response.headers.items():
        header_name_lower = header_name.lower()
        if header_name_lower == "set-cookie":
            redirect_response.headers.append(header_name, header_value)
            continue
        if header_name_lower in {"location", "content-length"}:
            continue
        redirect_response.headers[header_name] = header_value

    return redirect_response


# refer to https://github.com/fastapi-users/fastapi-users/blob/42ddc241b965475390e2bce887b084152ae1a2cd/fastapi_users/fastapi_users.py#L91
def create_onyx_oauth_router(
    oauth_client: BaseOAuth2,
    backend: AuthenticationBackend,
    state_secret: SecretType,
    redirect_url: Optional[str] = None,
    associate_by_email: bool = False,
    is_verified_by_default: bool = False,
    enable_pkce: bool = False,
) -> APIRouter:
    return get_oauth_router(
        oauth_client,
        backend,
        get_user_manager,
        state_secret,
        redirect_url,
        associate_by_email,
        is_verified_by_default,
        enable_pkce=enable_pkce,
    )


def get_oauth_router(
    oauth_client: BaseOAuth2,
    backend: AuthenticationBackend,
    get_user_manager: UserManagerDependency[models.UP, models.ID],
    state_secret: SecretType,
    redirect_url: Optional[str] = None,
    associate_by_email: bool = False,
    is_verified_by_default: bool = False,
    *,
    csrf_token_cookie_name: str = CSRF_TOKEN_COOKIE_NAME,
    csrf_token_cookie_path: str = "/",
    csrf_token_cookie_domain: Optional[str] = None,
    csrf_token_cookie_secure: Optional[bool] = None,
    csrf_token_cookie_httponly: bool = True,
    csrf_token_cookie_samesite: Optional[Literal["lax", "strict", "none"]] = "lax",
    enable_pkce: bool = False,
) -> APIRouter:
    """Generate a router with the OAuth routes."""
    router = APIRouter()
    callback_route_name = f"oauth:{oauth_client.name}.{backend.name}.callback"

    if redirect_url is not None:
        oauth2_authorize_callback = OAuth2AuthorizeCallback(
            oauth_client,
            redirect_url=redirect_url,
        )
    else:
        oauth2_authorize_callback = OAuth2AuthorizeCallback(
            oauth_client,
            route_name=callback_route_name,
        )

    async def null_access_token_state() -> tuple[OAuth2Token, Optional[str]] | None:
        return None

    async def exchanged_access_token_state(
        request: Request,
        code: Optional[str] = None,
        code_verifier: Optional[str] = None,
        state: Optional[str] = None,
        error: Optional[str] = None,
    ) -> tuple[OAuth2Token, Optional[str]]:
        try:
            return await oauth2_authorize_callback(
                request, code, code_verifier, state, error
            )
        except OAuth2AuthorizeCallbackError as e:
            exchange_error = e.__cause__
            if not isinstance(exchange_error, GetAccessTokenError):
                raise
            count_failure(LoginFailure.OAUTH)
            log_token_exchange_failure(exchange_error)
            raise OnyxError(
                OnyxErrorCode.VALIDATION_ERROR
                if is_authorization_code_rejected(exchange_error)
                else OnyxErrorCode.BAD_GATEWAY,
                "Authorization code exchange failed",
            ) from e

    access_token_state_dependency = (
        exchanged_access_token_state if not enable_pkce else null_access_token_state
    )

    if csrf_token_cookie_secure is None:
        csrf_token_cookie_secure = WEB_DOMAIN.startswith("https")

    @router.get(
        "/authorize",
        name=f"oauth:{oauth_client.name}.{backend.name}.authorize",
        response_model=OAuth2AuthorizeResponse,  # no-response-model: allow the handler also returns a Response, so the annotation is a union
    )
    async def authorize(
        request: Request,
        response: Response,
        redirect: bool = Query(False),
        scopes: List[str] = Query(None),
        # Native-mobile SSO params (guarded/optional). Present => folded into the
        # signed state so the callback returns a PKCE one-time code, not a cookie.
        mobile_redirect_uri: str | None = Query(None),
        app_state: str | None = Query(None),
        app_code_challenge: str | None = Query(None),
    ) -> Response | OAuth2AuthorizeResponse:
        referral_source = request.cookies.get("referral_source", None)

        if redirect_url is not None:
            authorize_redirect_url = redirect_url
        else:
            # Use WEB_DOMAIN instead of request.url_for() to prevent host
            # header poisoning — request.url_for() trusts the Host header.
            callback_path = request.app.url_path_for(callback_route_name)
            authorize_redirect_url = f"{WEB_DOMAIN}{callback_path}"

        next_url = sanitize_next_url(request.query_params.get("next"))

        csrf_token = generate_csrf_token()
        state_data: Dict[str, str] = {
            "next_url": next_url,
            "referral_source": referral_source or "default_referral",
            CSRF_TOKEN_KEY: csrf_token,
        }
        # Playground: "start a new team" rides the signed state through the IdP.
        if request.query_params.get("start_new_team") == "true":
            state_data["start_new_team"] = "true"
        # Playground: the web callback first shows a progress page, because the
        # callback may build a new workspace. A native app needs a plain redirect.
        if IS_PLAYGROUND and mobile_redirect_uri is None:
            state_data[PROGRESS_PAGE_STATE_KEY] = "true"
        # No-op for web; for mobile, marks the signed state for complete_mobile_sso.
        apply_mobile_state(
            state_data, mobile_redirect_uri, app_state, app_code_challenge
        )
        state = generate_state_token(state_data, state_secret)
        pkce_cookie: tuple[str, str] | None = None

        if enable_pkce:
            code_verifier, code_challenge = generate_pkce_pair()
            pkce_cookie_name = get_pkce_cookie_name(state)
            pkce_cookie = (pkce_cookie_name, code_verifier)
            authorization_url = await oauth_client.get_authorization_url(
                authorize_redirect_url,
                state,
                scopes,
                code_challenge=code_challenge,
                code_challenge_method="S256",
            )
        else:
            # Get the basic authorization URL
            authorization_url = await oauth_client.get_authorization_url(
                authorize_redirect_url,
                state,
                scopes,
            )

        # For Google OAuth, add parameters to request refresh tokens
        if oauth_client.name == "google":
            authorization_url = add_url_params(
                authorization_url, {"access_type": "offline", "prompt": "consent"}
            )

        def set_oauth_cookie(
            target_response: Response,
            *,
            key: str,
            value: str,
        ) -> None:
            target_response.set_cookie(
                key=key,
                value=value,
                max_age=STATE_TOKEN_LIFETIME_SECONDS,
                path=csrf_token_cookie_path,
                domain=csrf_token_cookie_domain,
                secure=csrf_token_cookie_secure,
                httponly=csrf_token_cookie_httponly,
                samesite=csrf_token_cookie_samesite,
            )

        response_with_cookies: Response
        if redirect:
            response_with_cookies = RedirectResponse(authorization_url, status_code=302)
        else:
            response_with_cookies = response

        set_oauth_cookie(
            response_with_cookies,
            key=csrf_token_cookie_name,
            value=csrf_token,
        )
        if pkce_cookie is not None:
            pkce_cookie_name, code_verifier = pkce_cookie
            set_oauth_cookie(
                response_with_cookies,
                key=pkce_cookie_name,
                value=code_verifier,
            )

        if redirect:
            return response_with_cookies

        return OAuth2AuthorizeResponse(authorization_url=authorization_url)

    @log_function_time()
    @router.get(
        "/callback",
        name=callback_route_name,
        description="The response varies based on the authentication backend used.",
        responses={
            # http-exception: allow OpenAPI response key, not a raised error
            status.HTTP_400_BAD_REQUEST: {
                "model": ErrorModel,
                "content": {
                    "application/json": {
                        "examples": {
                            "INVALID_STATE_TOKEN": {
                                "summary": "Invalid state token.",
                                "value": None,
                            },
                            ErrorCode.LOGIN_BAD_CREDENTIALS: {
                                "summary": "User is inactive.",
                                "value": {"detail": ErrorCode.LOGIN_BAD_CREDENTIALS},
                            },
                        }
                    }
                },
            },
        },
    )
    @count_login_failures(LoginFailure.OAUTH)
    async def callback(
        request: Request,
        access_token_state: Tuple[OAuth2Token, Optional[str]] | None = Depends(
            access_token_state_dependency
        ),
        code: Optional[str] = None,
        state: Optional[str] = None,
        error: Optional[str] = None,
        user_manager: BaseUserManager[models.UP, models.ID] = Depends(get_user_manager),
        strategy: Strategy[models.UP, models.ID] = Depends(backend.get_strategy),
    ) -> Response:
        pkce_cookie_name: str | None = None

        def delete_pkce_cookie(response: Response) -> None:
            if enable_pkce and pkce_cookie_name:
                response.delete_cookie(
                    key=pkce_cookie_name,
                    path=csrf_token_cookie_path,
                    domain=csrf_token_cookie_domain,
                    secure=csrf_token_cookie_secure,
                    httponly=csrf_token_cookie_httponly,
                    samesite=csrf_token_cookie_samesite,
                )

        def build_error_response(exc: OnyxError) -> JSONResponse:
            count_failure(LoginFailure.OAUTH)
            log_onyx_error(exc)
            error_response = onyx_error_to_json_response(exc)
            delete_pkce_cookie(error_response)
            return error_response

        def decode_and_validate_state(state_value: str) -> Dict[str, str]:
            return decode_and_validate_oauth_state(
                request=request,
                state_value=state_value,
                state_secret=state_secret,
                csrf_token_cookie_name=csrf_token_cookie_name,
            )

        token: OAuth2Token
        state_data: Dict[str, str]

        # `code`, `state`, and `error` are read directly only in the PKCE path.
        # In the non-PKCE path, `oauth2_authorize_callback` consumes them.
        if enable_pkce:
            if state is not None:
                pkce_cookie_name = get_pkce_cookie_name(state)

            if error is not None:
                return build_error_response(
                    OnyxError(
                        OnyxErrorCode.VALIDATION_ERROR,
                        "Authorization request failed or was denied",
                    )
                )
            if code is None:
                return build_error_response(
                    OnyxError(
                        OnyxErrorCode.VALIDATION_ERROR,
                        "Missing authorization code in OAuth callback",
                    )
                )
            if state is None:
                return build_error_response(
                    OnyxError(
                        OnyxErrorCode.VALIDATION_ERROR,
                        "Missing state parameter in OAuth callback",
                    )
                )

            state_value = state

            if redirect_url is not None:
                callback_redirect_url = redirect_url
            else:
                callback_path = request.app.url_path_for(callback_route_name)
                callback_redirect_url = f"{WEB_DOMAIN}{callback_path}"

            code_verifier = request.cookies.get(cast(str, pkce_cookie_name))
            if not code_verifier:
                return build_error_response(
                    OnyxError(
                        OnyxErrorCode.VALIDATION_ERROR,
                        "Missing PKCE verifier cookie in OAuth callback",
                    )
                )

            try:
                state_data = decode_and_validate_state(state_value)
            except OnyxError as e:
                return build_error_response(e)

            try:
                token = await oauth_client.get_access_token(
                    code, callback_redirect_url, code_verifier
                )
            except GetAccessTokenError as e:
                log_token_exchange_failure(e)
                return build_error_response(
                    OnyxError(
                        OnyxErrorCode.VALIDATION_ERROR,
                        "Authorization code exchange failed",
                    )
                )
        else:
            if access_token_state is None:
                raise OnyxError(
                    OnyxErrorCode.INTERNAL_ERROR, "Missing OAuth callback state"
                )
            token, callback_state = access_token_state
            if callback_state is None:
                raise OnyxError(
                    OnyxErrorCode.VALIDATION_ERROR,
                    "Missing state parameter in OAuth callback",
                )
            state_data = decode_and_validate_state(callback_state)

        login = partial(
            complete_login_flow,
            oauth_client=oauth_client,
            token=token,
            state_data=state_data,
            request=request,
            user_manager=user_manager,
            backend=backend,
            strategy=strategy,
            associate_by_email=associate_by_email,
            is_verified_by_default=is_verified_by_default,
        )
        if enable_pkce:
            try:
                redirect_response = await login()
            except OnyxError as e:
                return build_error_response(e)
            delete_pkce_cookie(redirect_response)
            return redirect_response

        return await login()

    return router
