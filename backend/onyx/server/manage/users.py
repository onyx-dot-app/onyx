import csv
import io
from datetime import datetime, timedelta, timezone
from typing import Any, cast
from urllib.parse import quote, urlencode
from uuid import UUID

import jwt
from email_validator import EmailNotValidError, EmailUndeliverableError, validate_email
from fastapi import APIRouter, Body, Depends, Query, Request, Response, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, field_validator
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from onyx.auth.anonymous_user import fetch_anonymous_user_info
from onyx.auth.email_utils import send_user_email_invite
from onyx.auth.invited_users import (
    add_invited_users,
    get_invited_users,
    remove_user_from_invited_users,
)
from onyx.auth.permissions import (
    RESOURCE_GRANTING_PERMISSIONS,
    get_effective_permissions,
    has_global_permission,
    has_permission,
    require_permission,
    token_allows,
)
from onyx.auth.scoped_permissions import get_scoped_groups
from onyx.auth.session_tokens import (
    SessionRejection,
    build_session_rejection_error,
    classify_session_token_value,
    clear_unrecognized_session_cookie,
)
from onyx.auth.users import (
    anonymous_user_enabled,
    enforce_seat_limit_locked,
    get_anonymous_user,
    optional_user,
    scope_exempt,
)
from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CacheBackend
from onyx.configs.app_configs import (
    AUTH_BACKEND,
    EMAIL_CONFIGURED,
    ENABLE_EMAIL_INVITES,
    INTEGRATION_TESTS_MODE,
    NUM_FREE_TRIAL_USER_INVITES,
    REDIS_AUTH_KEY_PREFIX,
    SESSION_EXPIRE_TIME_SECONDS,
    USER_AUTH_SECRET,
    WEB_DOMAIN,
    AuthBackend,
)
from onyx.configs.constants import (
    APPEARANCE_COOKIE_NAME,
    FASTAPI_USERS_AUTH_COOKIE_NAME,
    NEXT_LOCALE_COOKIE_NAME,
    PUBLIC_API_TAGS,
    FileOrigin,
)
from onyx.db.api_key import fetch_api_key_chat_scope
from onyx.db.api_key_email import is_api_key_email_address
from onyx.db.engine.sql_engine import get_session, get_session_with_shared_schema
from onyx.db.enums import AccountType, Permission, PermissionAuthority
from onyx.db.file_record import get_filerecord_by_file_id_optional
from onyx.db.memory import (
    get_user_placeholder_values,
    list_memory_files,
    list_memory_line_sources,
)
from onyx.db.models import User
from onyx.db.models import UserPreferences as UserPreferencesModel
from onyx.db.pinned_personas import set_pinned_personas
from onyx.db.skill import transfer_private_plugins__no_commit
from onyx.db.tenant_invite_counter import (
    release_trial_invites,
    reserve_trial_invites,
    trial_invites_sent,
)
from onyx.db.user_file import fetch_recent_user_files
from onyx.db.user_preferences import (
    activate_user,
    deactivate_user,
    fetch_user_preferences,
    get_all_user_assistant_specific_configs,
    get_latest_access_token_for_user,
    update_assistant_preferences,
    upsert_user_preferences__no_commit,
)
from onyx.db.users import (
    batch_get_last_active,
    batch_get_user_groups,
    delete_user_from_db,
    fetch_scim_synced_user_ids,
    fetch_user_by_id,
    get_all_accepted_users,
    get_all_user_emails,
    get_all_users,
    get_page_of_filtered_users,
    get_total_filtered_users_count,
    get_user_by_email,
    get_user_counts_by_account_type_and_status,
    replace_user_profile_image_file_id,
    set_user_admin_access,
    update_user_profile__no_commit,
    user_is_admin,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.file_store import get_default_file_store
from onyx.file_store.serving import (
    INLINE_SAFE_IMAGE_MIME_TYPES,
    RESPONSE_POLICY_VERSION,
    resolve_inline_disposition,
)
from onyx.file_store.staging import delete_files_best_effort
from onyx.key_value_store.factory import get_kv_store
from onyx.llm.models import ReasoningEffort, parse_user_selectable_reasoning_effort

# no-direct-redis: allow session store for AUTH_BACKEND=redis
from onyx.redis.redis_pool import get_raw_redis_client
from onyx.server.documents.models import PaginatedReturn
from onyx.server.features.projects.models import UserFileSnapshot
from onyx.server.manage.invite_rate_limit import (
    INVITE_RATE_LIMIT_CACHE_TIMEOUT_S,
    enforce_invite_rate_limit,
    enforce_remove_invited_rate_limit,
    refund_invite_rate_limit,
)
from onyx.server.manage.models import (
    AllUsersResponse,
    AppearanceRequest,
    AutoScrollRequest,
    BulkInviteResponse,
    ChatBackgroundRequest,
    DefaultAppModeRequest,
    DefaultBrowserRequest,
    EmailInviteStatus,
    InviteRateLimitReceipt,
    LanguageRequest,
    MemoryFile,
    PersonalizationUpdateRequest,
    PinnedAssistantsResponse,
    ReorderPinnedAssistantsRequest,
    TenantInfo,
    TenantSnapshot,
    ThemePreferenceRequest,
    TransferPrivatePluginsRequest,
    TransferPrivatePluginsResponse,
    UserAdminAccessUpdateRequest,
    UserByEmail,
    UserInfo,
    UserPermissionsResponse,
    UserPlaceholderValues,
    UserProfileImageResponse,
    UserSpecificAssistantPreference,
    UserSpecificAssistantPreferences,
)
from onyx.server.manage.profile_image import (
    MAX_PROFILE_IMAGE_UPLOAD_BYTES,
    PROFILE_IMAGE_MIME_TYPE,
    normalize_profile_image,
)
from onyx.server.models import (
    FullUserSnapshot,
    InvitedUserSnapshot,
    MinimalUserSnapshot,
    UserGroupInfo,
)
from onyx.server.security.store import get_security_settings
from onyx.server.settings.models import ThemeColors, Tier
from onyx.server.settings.store import resolve_user_language
from onyx.server.settings.tier_order import get_current_tier, tier_at_least
from onyx.server.usage_limits import (
    check_team_invites,
    is_tenant_on_trial_fn,
    team_admission,
)
from onyx.server.utils import BasicAuthenticationError
from onyx.utils.audit import (
    AuditAction,
    AuditOutcome,
    actor_from_user,
    emit_audit_event,
)
from onyx.utils.csv_utils import sanitize_csv_cell
from onyx.utils.file import read_upload_within_limit
from onyx.utils.logger import setup_logger
from onyx.utils.variable_functionality import (
    fetch_ee_implementation_or_noop,
    fetch_versioned_implementation_with_fallback,
)
from shared_configs.configs import MULTI_TENANT
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()
router = APIRouter()

USERS_PAGE_SIZE = 10


@router.patch("/manage/admin/users/admin-access", tags=PUBLIC_API_TAGS)
def set_user_admin_access_endpoint(
    admin_access_update_request: UserAdminAccessUpdateRequest,
    current_user: User = Depends(
        require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)
    ),
    db_session: Session = Depends(get_session),
) -> None:
    target = get_user_by_email(
        email=admin_access_update_request.user_email, db_session=db_session
    )
    if not target:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "User not found")

    was_admin = user_is_admin(target)
    if was_admin == admin_access_update_request.is_admin:
        return

    set_user_admin_access(
        db_session=db_session,
        actor=current_user,
        target=target,
        is_admin=admin_access_update_request.is_admin,
    )

    emit_audit_event(
        AuditAction.USER_ROLE_CHANGE,
        AuditOutcome.SUCCESS,
        actor=actor_from_user(current_user),
        resource_type="user",
        resource_id=str(target.id),
        extra={
            "target_email": target.email,
            "previous_is_admin": was_admin,
            "is_admin": admin_access_update_request.is_admin,
        },
    )


class TestUpsertRequest(BaseModel):
    email: str


@router.post("/manage/users/test-upsert-user")
async def test_upsert_user(
    request: TestUpsertRequest,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
) -> None | FullUserSnapshot:
    """Test endpoint for upsert_saml_user. Only used for integration testing."""
    if not INTEGRATION_TESTS_MODE:
        raise OnyxError(OnyxErrorCode.NOT_FOUND)

    user = await fetch_ee_implementation_or_noop(
        "onyx.server.saml", "upsert_saml_user", None
    )(email=request.email)
    return (
        FullUserSnapshot.from_user_model(
            user,
            is_admin=user_is_admin(user),
        )
        if user
        else None
    )


@router.get("/manage/users/accepted", tags=PUBLIC_API_TAGS)
def list_accepted_users(
    q: str | None = Query(default=None),
    page_num: int = Query(0, ge=0),
    page_size: int = Query(10, ge=1, le=1000),
    is_active: bool | None = Query(default=None),
    account_types: list[AccountType] = Query(default=[]),
    # Accepted only to raise a clear error for callers still sending the
    # removed ``roles`` filter; would otherwise be silently ignored by FastAPI
    # and return unfiltered results.
    roles: list[str] = Query(default=[], deprecated=True, include_in_schema=False),
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> PaginatedReturn[FullUserSnapshot]:
    if roles:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "The 'roles' query parameter has been removed. Use 'account_types' "
            "(values: standard, bot, ext_perm_user, service_account, anonymous) "
            "instead. Admin status is no longer a user role — it derives from "
            "group membership and is returned on each user as 'is_admin'.",
        )

    filtered_accepted_users = get_page_of_filtered_users(
        db_session=db_session,
        page_size=page_size,
        page_num=page_num,
        email_filter_string=q,
        is_active_filter=is_active,
        account_type_filter=account_types or None,
    )

    total_accepted_users_count = get_total_filtered_users_count(
        db_session=db_session,
        email_filter_string=q,
        is_active_filter=is_active,
        account_type_filter=account_types or None,
    )

    if not filtered_accepted_users:
        return PaginatedReturn(
            items=[],
            total_items=total_accepted_users_count,
        )

    user_ids = [user.id for user in filtered_accepted_users]
    groups_by_user = batch_get_user_groups(db_session, user_ids, include_default=True)
    last_active_by_user = batch_get_last_active(db_session, user_ids)

    scim_synced_ids: set[UUID] = set()
    try:
        scim_synced_ids = fetch_scim_synced_user_ids(db_session, user_ids)
    except Exception:
        logger.warning(
            "Failed to fetch SCIM mappings; marking all users as non-synced",
            exc_info=True,
        )

    return PaginatedReturn(
        items=[
            FullUserSnapshot.from_user_model(
                user,
                groups=[
                    UserGroupInfo(id=gid, name=gname)
                    for gid, gname in groups_by_user.get(user.id, [])
                ],
                is_scim_synced=user.id in scim_synced_ids,
                is_admin=user_is_admin(user),
                last_active=last_active_by_user.get(user.id),
            )
            for user in filtered_accepted_users
        ],
        total_items=total_accepted_users_count,
    )


@router.get("/manage/users/accepted/all", tags=PUBLIC_API_TAGS)
def list_all_accepted_users(
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> list[FullUserSnapshot]:
    """Returns all accepted users without pagination.
    Used by the admin Users page for client-side filtering/sorting."""
    users = get_all_accepted_users(db_session=db_session)

    if not users:
        return []

    user_ids = [user.id for user in users]
    groups_by_user = batch_get_user_groups(db_session, user_ids, include_default=True)
    last_active_by_user = batch_get_last_active(db_session, user_ids)

    scim_synced_ids: set[UUID] = set()
    try:
        scim_synced_ids = fetch_scim_synced_user_ids(db_session, user_ids)
    except Exception:
        logger.warning(
            "Failed to fetch SCIM mappings; marking all users as non-synced",
            exc_info=True,
        )

    return [
        FullUserSnapshot.from_user_model(
            user,
            groups=[
                UserGroupInfo(id=gid, name=gname)
                for gid, gname in groups_by_user.get(user.id, [])
            ],
            is_scim_synced=user.id in scim_synced_ids,
            is_admin=user_is_admin(user),
            last_active=last_active_by_user.get(user.id),
        )
        for user in users
    ]


@router.get("/manage/users/counts")
def get_user_counts(
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> dict[str, dict[str, int]]:
    return get_user_counts_by_account_type_and_status(db_session)


@router.get("/manage/users/invited", tags=PUBLIC_API_TAGS)
def list_invited_users(
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> list[InvitedUserSnapshot]:
    invited_emails = get_invited_users()

    active_user_emails = set(get_all_user_emails(db_session))
    filtered_invited_emails = [
        email for email in invited_emails if email not in active_user_emails
    ]

    return [InvitedUserSnapshot(email=email) for email in filtered_invited_emails]


def _snapshots_with_groups(
    db_session: Session,
    accepted: list[User],
    slack: list[User],
    visible_group_ids: set[int] | None = None,
) -> tuple[list[FullUserSnapshot], list[FullUserSnapshot]]:
    """One membership lookup for both lists. Slack users are included because bot
    memberships predating the join gate can still exist."""
    groups_by_user = batch_get_user_groups(
        db_session,
        [user.id for user in (*accepted, *slack)],
        include_default=True,
    )
    is_scoped = visible_group_ids is not None

    def to_snapshot(user: User) -> FullUserSnapshot:
        return FullUserSnapshot.from_user_model(
            user,
            groups=[
                UserGroupInfo(id=gid, name=gname)
                for gid, gname in groups_by_user.get(user.id, [])
                if visible_group_ids is None or gid in visible_group_ids
            ],
            is_admin=False if is_scoped else user_is_admin(user),
        )

    return [to_snapshot(user) for user in accepted], [
        to_snapshot(user) for user in slack
    ]


@router.get("/manage/users", tags=PUBLIC_API_TAGS)
def list_all_users(
    q: str | None = None,
    accepted_page: int | None = None,
    slack_users_page: int | None = None,
    invited_page: int | None = None,
    include_api_keys: bool = False,
    current_user: User = Depends(
        require_permission(Permission.READ_USERS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> AllUsersResponse:
    is_global = has_global_permission(current_user, Permission.READ_USERS)
    visible_group_ids = (
        None
        if is_global
        else get_scoped_groups(current_user, db_session, Permission.MANAGE_USER_GROUPS)
    )
    if not is_global:
        include_api_keys = False

    users = get_all_users(
        db_session,
        email_filter_string=q,
        include_api_key_users=include_api_keys,
        with_permissions=is_global,
    )

    slack_users: list[User] = []
    accepted_users: list[User] = []
    for user in users:
        if user.account_type == AccountType.BOT:
            slack_users.append(user)
        else:
            accepted_users.append(user)

    all_active_emails = {user.email for user in users}
    invited_emails = (
        [email for email in get_invited_users() if email not in all_active_emails]
        if is_global
        else []
    )

    if q:
        # Plain case-insensitive substring match (mirrors the ilike used for
        # accepted users). Never compile q as a regex: it is attacker-controlled
        # and a crafted pattern can cause catastrophic backtracking (ReDoS).
        q_lower = q.lower()
        invited_emails = [email for email in invited_emails if q_lower in email.lower()]

    accepted_count = len(accepted_users)
    slack_users_count = len(slack_users)
    invited_count = len(invited_emails)

    if accepted_page is None or invited_page is None or slack_users_page is None:
        accepted_snapshots, slack_snapshots = _snapshots_with_groups(
            db_session, accepted_users, slack_users, visible_group_ids
        )
        return AllUsersResponse(
            accepted=accepted_snapshots,
            slack_users=slack_snapshots,
            invited=[InvitedUserSnapshot(email=email) for email in invited_emails],
            accepted_pages=1,
            invited_pages=1,
            slack_users_pages=1,
        )

    # Otherwise, return paginated results. Slice before building snapshots so
    # only the requested page is serialized.
    accepted_snapshots, slack_snapshots = _snapshots_with_groups(
        db_session,
        accepted_users[
            accepted_page * USERS_PAGE_SIZE : (accepted_page + 1) * USERS_PAGE_SIZE
        ],
        slack_users[
            slack_users_page * USERS_PAGE_SIZE : (slack_users_page + 1)
            * USERS_PAGE_SIZE
        ],
        visible_group_ids,
    )
    return AllUsersResponse(
        accepted=accepted_snapshots,
        slack_users=slack_snapshots,
        invited=[
            InvitedUserSnapshot(email=email)
            for email in invited_emails[
                invited_page * USERS_PAGE_SIZE : (invited_page + 1) * USERS_PAGE_SIZE
            ]
        ],
        accepted_pages=(accepted_count + USERS_PAGE_SIZE - 1) // USERS_PAGE_SIZE,
        invited_pages=(invited_count + USERS_PAGE_SIZE - 1) // USERS_PAGE_SIZE,
        slack_users_pages=(slack_users_count + USERS_PAGE_SIZE - 1) // USERS_PAGE_SIZE,
    )


@router.get("/manage/users/download")
def download_users_csv(
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> StreamingResponse:
    """Download all users as a CSV file."""
    users = get_all_users(db_session)

    output = io.StringIO()
    writer = csv.writer(output)

    writer.writerow(["Email", "Role", "Status"])

    # Write user data. Emails are user-supplied (a local part can legally
    # start with a formula trigger like `=`), so sanitize to prevent
    # CSV/formula injection against the admin opening the export.
    for user in users:
        writer.writerow(
            [
                sanitize_csv_cell(user.email),
                user.account_type.value if user.account_type else "",
                "Active" if user.is_active else "Inactive",
            ]
        )

    csv_content = output.getvalue()
    output.close()

    return StreamingResponse(
        io.BytesIO(csv_content.encode("utf-8")),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment;"},
    )


def _remove_added_mappings(tenant_id: str, added_emails: list[str]) -> None:
    """Take back the invitations a failed invite request added. A failure
    here is logged and not raised, because the caller needs the first error."""
    for email in added_emails:
        try:
            fetch_ee_implementation_or_noop(
                "onyx.db.user_tenant_mapping", "remove_invited_user_from_tenant", None
            )(email, tenant_id)
        except Exception:
            logger.exception(
                "Could not remove the mapping of a failed invite: tenant=%s", tenant_id
            )


# One bad address must not stop the emails after it, and a mail server that
# is down must not hold the request for a timeout per address.
_MAX_CONSECUTIVE_INVITE_EMAIL_FAILURES = 3


def _trial_invite_cap_error() -> OnyxError:
    return OnyxError(
        OnyxErrorCode.TRIAL_INVITE_LIMIT_EXCEEDED,
        "You have hit your invite limit. Please upgrade for unlimited invites.",
    )


def _is_over_trial_invite_cap(tenant_id: str, num_new_invites: int) -> bool:
    """A read with no reservation. False when the counter cannot be read."""
    try:
        with get_session_with_shared_schema() as shared_session:
            sent = trial_invites_sent(shared_session, tenant_id)
    except Exception:
        logger.exception("Could not read the trial invite counter")
        return False
    return sent + num_new_invites > NUM_FREE_TRIAL_USER_INVITES


@router.put("/manage/admin/users", tags=PUBLIC_API_TAGS)
def bulk_invite_users(
    emails: list[str] = Body(..., embed=True),
    current_user: User = Depends(
        require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)
    ),
    db_session: Session = Depends(get_session),
) -> BulkInviteResponse:
    """emails are string validated. If any email fails validation, no emails are
    invited and an exception is raised."""
    tenant_id = get_current_tenant_id()

    new_invited_emails = []
    email: str

    try:
        for email in emails:
            # Allow syntactically valid emails without DNS deliverability checks; tests use test domains
            email_info = validate_email(email, check_deliverability=False)
            new_invited_emails.append(email_info.normalized)
        # A repeated address is one invite, whatever its letter case.
        first_by_identity: dict[str, str] = {}
        for address in new_invited_emails:
            first_by_identity.setdefault(address.lower(), address)
        new_invited_emails = list(first_by_identity.values())

    except (EmailUndeliverableError, EmailNotValidError) as e:
        raise OnyxError(
            OnyxErrorCode.BAD_REQUEST,
            f"Invalid email address: {email} - {str(e)}",  # ty: ignore[possibly-unresolved-reference]
        )

    # One change to the team at a time on the playground.
    with team_admission(tenant_id):
        # Count only new users (not already invited or existing) that need
        # seats.
        # Compared without letter case, as sign-in and the tenant mapping do.
        existing_users = {e.lower() for e in get_all_user_emails(db_session)}
        already_invited = {e.lower() for e in get_invited_users()}
        emails_needing_seats = [
            e
            for e in new_invited_emails
            if e.lower() not in existing_users and e.lower() not in already_invited
        ]

        # The playground's team rules. Before the trial counter, so a refused
        # invite does not use up the trial's invites.
        check_team_invites(
            db_session, tenant_id, current_user.email, emails_needing_seats
        )

        # Must run before the trial counter reservation — a seat-limit
        # failure must not burn trial quota. Self-hosted only: the cloud
        # check runs inside add_users_to_tenant, atomic with the mapping
        # insert. Locking here too re-acquires the tenant advisory lock on
        # a second connection and self-deadlocks (#10900).
        if emails_needing_seats and not MULTI_TENANT:
            enforce_seat_limit_locked(
                db_session, seats_needed=len(emails_needing_seats)
            )

        trial_invite_reservation = 0
        invite_cache: CacheBackend | None = None
        rate_limit_receipt = InviteRateLimitReceipt()

        def release_invite_budget() -> None:
            """Give back the trial invites and the rate limit counts this
            request took. Never raises, so the caller's error is the one seen."""
            if invite_cache is not None:
                refund_invite_rate_limit(invite_cache, rate_limit_receipt)
            if trial_invite_reservation == 0:
                return
            try:
                with get_session_with_shared_schema() as comp_session:
                    release_trial_invites(
                        comp_session, tenant_id, trial_invite_reservation
                    )
                    comp_session.commit()
            except Exception:
                logger.exception(
                    "tenant_invite_counter release failed for tenant=%s, "
                    "slots burned=%d",
                    tenant_id,
                    trial_invite_reservation,
                )

        if MULTI_TENANT and is_tenant_on_trial_fn(tenant_id):
            invite_cache = get_cache_backend(
                tenant_id=tenant_id,
                operation_timeout_s=INVITE_RATE_LIMIT_CACHE_TIMEOUT_S,
            )
            # Before the reservation, so no cache call runs while the counter row
            # is locked. A request with no new invites still counts, so repeats of
            # sent invites cannot pass the per-minute limit.
            num_new_invites = len(emails_needing_seats)
            try:
                rate_limit_receipt = enforce_invite_rate_limit(
                    cache=invite_cache,
                    admin_user_id=current_user.id,
                    num_invites=num_new_invites,
                    tenant_id=tenant_id,
                )
            except OnyxError:
                # A rate limit resets and the cap does not, so a batch that
                # both reject gets the cap's answer.
                if num_new_invites > 0 and _is_over_trial_invite_cap(
                    tenant_id, num_new_invites
                ):
                    raise _trial_invite_cap_error()
                raise
            # Enforce the trial invite cap via the monotonic `tenant_invite_counter`.
            # The UPSERT holds a row-level lock on `tenant_id` during the UPDATE, so
            # concurrent bulk-invite flows for the same tenant are serialized without
            # an advisory lock. On reject we ROLLBACK so the reservation does not stick.
            if num_new_invites > 0:
                try:
                    with get_session_with_shared_schema() as shared_session:
                        new_total = reserve_trial_invites(
                            shared_session, tenant_id, num_new_invites
                        )
                        if new_total > NUM_FREE_TRIAL_USER_INVITES:
                            shared_session.rollback()
                            raise _trial_invite_cap_error()
                        shared_session.commit()
                except Exception:
                    # A batch the cap rejects, or one whose reservation fails,
                    # counts against no rate limit.
                    release_invite_budget()
                    raise
                trial_invite_reservation = num_new_invites

        added_emails: list[str] = []
        try:
            if MULTI_TENANT:
                # An invitation holds no seat on cloud. The seat is billed
                # when the invited person signs up or accepts.
                added_emails = (
                    fetch_ee_implementation_or_noop(
                        "onyx.db.user_tenant_mapping", "add_users_to_tenant", None
                    )(new_invited_emails, tenant_id)
                    or []
                )

            number_of_invited_users = add_invited_users(new_invited_emails)
        except Exception:
            # The invites did not reach the store, so the mappings this request
            # added and the budget it took go back.
            _remove_added_mappings(tenant_id, added_emails)
            release_invite_budget()
            raise

    # send out email invitations only to new users (not already invited or existing)
    if not ENABLE_EMAIL_INVITES:
        email_invite_status = EmailInviteStatus.DISABLED
    elif not EMAIL_CONFIGURED:
        email_invite_status = EmailInviteStatus.NOT_CONFIGURED
    else:
        # The invites are stored. End the transaction, so that no sign-up waits
        # for its seat lock while the emails go out.
        try:
            db_session.commit()
        except SQLAlchemyError:
            # A lost connection also frees the lock, and a repeated request
            # sends no email to a stored invite. So send the emails now.
            logger.exception("Could not end the invite transaction")
        email_invite_status = EmailInviteStatus.SENT
        consecutive_failures = 0
        for email in emails_needing_seats:
            try:
                send_user_email_invite(email, current_user)
                consecutive_failures = 0
            except Exception as e:
                logger.error("Error sending email invite to an invited user: %s", e)
                email_invite_status = EmailInviteStatus.SEND_FAILED
                consecutive_failures += 1
                if consecutive_failures == _MAX_CONSECUTIVE_INVITE_EMAIL_FAILURES:
                    logger.error(
                        "Email server looks down. The other invites get no email."
                    )
                    break

    # Genuinely-new invites (not existing or already-invited) are the accounts
    # an admin is provisioning access for; re-invites of known emails are no-ops.
    if emails_needing_seats:
        emit_audit_event(
            AuditAction.USER_CREATE,
            AuditOutcome.SUCCESS,
            actor=actor_from_user(current_user),
            resource_type="user",
            extra={"invited_emails": emails_needing_seats},
        )

    return BulkInviteResponse(
        invited_count=number_of_invited_users,
        email_invite_status=email_invite_status,
    )


@router.patch("/manage/admin/remove-invited-user", tags=PUBLIC_API_TAGS)
def remove_invited_user(
    user_email: UserByEmail,
    current_user: User = Depends(
        require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)
    ),
) -> int:
    tenant_id = get_current_tenant_id()
    if MULTI_TENANT and is_tenant_on_trial_fn(tenant_id):
        enforce_remove_invited_rate_limit(
            cache=get_cache_backend(tenant_id=tenant_id),
            admin_user_id=current_user.id,
        )
    # One change to the team at a time on the playground.
    with team_admission(tenant_id):
        if MULTI_TENANT:
            fetch_ee_implementation_or_noop(
                "onyx.db.user_tenant_mapping", "remove_invited_user_from_tenant", None
            )(user_email.user_email, tenant_id)
        number_of_invited_users = remove_user_from_invited_users(user_email.user_email)

    return number_of_invited_users


@router.patch("/manage/admin/deactivate-user", tags=PUBLIC_API_TAGS)
def deactivate_user_api(
    user_email: UserByEmail,
    current_user: User = Depends(
        require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)
    ),
    db_session: Session = Depends(get_session),
) -> None:
    if current_user.email == user_email.user_email:
        raise OnyxError(OnyxErrorCode.BAD_REQUEST, "You cannot deactivate yourself")

    user_to_deactivate = get_user_by_email(
        email=user_email.user_email, db_session=db_session
    )

    if not user_to_deactivate:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "User not found")

    if user_to_deactivate.is_active is False:
        logger.warning("%s is already deactivated", user_to_deactivate.email)

    if MULTI_TENANT:
        # Before the write, so the seat lock covers it.
        fetch_ee_implementation_or_noop(
            "onyx.server.tenants.billing", "release_member_seat", None
        )(db_session, get_current_tenant_id(), user_to_deactivate.email)

    deactivate_user(user_to_deactivate, db_session)

    emit_audit_event(
        AuditAction.USER_DEACTIVATE,
        AuditOutcome.SUCCESS,
        actor=actor_from_user(current_user),
        resource_type="user",
        resource_id=str(user_to_deactivate.id),
        extra={"target_email": user_to_deactivate.email},
    )

    # Invalidate license cache so used_seats reflects the new count
    # Only for self-hosted (non-multi-tenant) deployments
    if not MULTI_TENANT:
        fetch_ee_implementation_or_noop(
            "onyx.db.license", "invalidate_license_cache", None
        )()


@router.delete("/manage/admin/delete-user", tags=PUBLIC_API_TAGS)
async def delete_user(
    user_email: UserByEmail,
    current_user: User = Depends(
        require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)
    ),
    db_session: Session = Depends(get_session),
) -> None:
    user_to_delete = get_user_by_email(
        email=user_email.user_email, db_session=db_session
    )
    if not user_to_delete:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "User not found")

    if user_to_delete.is_active is True:
        logger.warning("%s must be deactivated before deleting", user_to_delete.email)
        raise OnyxError(
            OnyxErrorCode.BAD_REQUEST, "User must be deactivated before deleting"
        )

    # Capture identifiers before the row is detached/deleted below.
    deleted_user_id = str(user_to_delete.id)
    deleted_user_email = user_to_delete.email

    db_session.expunge(user_to_delete)

    try:
        tenant_id = get_current_tenant_id()
        fetch_ee_implementation_or_noop(
            "onyx.db.user_tenant_mapping", "remove_users_from_tenant", None
        )([user_email.user_email], tenant_id)
        delete_user_from_db(user_to_delete, db_session)
        logger.info("Deleted user %s", user_to_delete.email)

        emit_audit_event(
            AuditAction.USER_DELETE,
            AuditOutcome.SUCCESS,
            actor=actor_from_user(current_user),
            resource_type="user",
            resource_id=deleted_user_id,
            extra={"target_email": deleted_user_email},
        )

        # Invalidate license cache so used_seats reflects the new count
        # Only for self-hosted (non-multi-tenant) deployments
        if not MULTI_TENANT:
            fetch_ee_implementation_or_noop(
                "onyx.db.license", "invalidate_license_cache", None
            )()

    except OnyxError:
        db_session.rollback()
        raise
    except Exception as e:
        db_session.rollback()
        logger.error("Error deleting user %s: %s", user_to_delete.email, str(e))
        raise OnyxError(OnyxErrorCode.INTERNAL_ERROR, "Error deleting user")


@router.post("/manage/admin/transfer-private-plugins", tags=PUBLIC_API_TAGS)
def transfer_private_plugins(
    transfer_req: TransferPrivatePluginsRequest,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> TransferPrivatePluginsResponse:
    user = get_user_by_email(email=transfer_req.user_email, db_session=db_session)
    if user is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "User not found")
    result = transfer_private_plugins__no_commit(
        user_id=user.id,
        new_owner_user_id=transfer_req.new_owner_user_id,
        db_session=db_session,
    )
    db_session.commit()
    return TransferPrivatePluginsResponse(
        plugin_ids=result.plugin_ids, renames=result.renames
    )


@router.patch("/manage/admin/activate-user", tags=PUBLIC_API_TAGS)
def activate_user_api(
    user_email: UserByEmail,
    current_user: User = Depends(
        require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)
    ),
    db_session: Session = Depends(get_session),
) -> None:
    user_to_activate = get_user_by_email(
        email=user_email.user_email, db_session=db_session
    )
    if not user_to_activate:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "User not found")

    if user_to_activate.is_active is True:
        logger.warning("%s is already activated", user_to_activate.email)
        return

    enforce_seat_limit_locked(db_session, reactivated_email=user_to_activate.email)
    # Another request can have activated the user while this one waited for
    # the seat lock.
    db_session.refresh(user_to_activate)
    if user_to_activate.is_active:
        return

    activate_user(user_to_activate, db_session)

    emit_audit_event(
        AuditAction.USER_REACTIVATE,
        AuditOutcome.SUCCESS,
        actor=actor_from_user(current_user),
        resource_type="user",
        resource_id=str(user_to_activate.id),
        extra={"target_email": user_to_activate.email},
    )

    # Invalidate license cache so used_seats reflects the new count
    # Only for self-hosted (non-multi-tenant) deployments
    if not MULTI_TENANT:
        fetch_ee_implementation_or_noop(
            "onyx.db.license", "invalidate_license_cache", None
        )()


@router.get("/manage/admin/valid-domains")
def get_valid_domains(
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
) -> list[str]:
    return list(get_security_settings().valid_email_domains)


"""Endpoints for all"""


@router.get("/users", tags=PUBLIC_API_TAGS)
def list_all_users_basic_info(
    request: Request,
    include_api_keys: bool = False,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
    manageable_for: Permission | None = None,
) -> list[MinimalUserSnapshot]:
    """``manageable_for``: only the users the caller can give a resource to
    with that permission. A scoped manager gets itself and the members of the
    groups it manages, and a user or a token without the permission gets
    none."""
    if (
        manageable_for is not None
        and manageable_for not in RESOURCE_GRANTING_PERMISSIONS
    ):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "manageable_for must be a permission that gives resources.",
        )
    authority = None
    if manageable_for is not None:
        authority = (
            has_permission(user, manageable_for)
            if token_allows(request, manageable_for)
            else PermissionAuthority.NONE
        )
    if authority is PermissionAuthority.NONE:
        return []
    if (
        authority is None
        and get_security_settings().user_directory_admin_only
        and not (
            Permission.READ_USERS in get_effective_permissions(user)
            and token_allows(request, Permission.READ_USERS)
        )
    ):
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "You do not have the required permissions for this action.",
        )

    users = get_all_users(
        db_session,
        grantable_by=user if authority is PermissionAuthority.SCOPED else None,
    )
    return [
        MinimalUserSnapshot.from_user_model(u)
        for u in users
        if u.account_type != AccountType.BOT
        and (include_api_keys or not is_api_key_email_address(u.email))
    ]


def get_current_auth_token_expiry_redis(
    user: User, request: Request
) -> datetime | None:
    """
    Reads the logical expiry embedded in the Redis token value; the physical TTL
    outlives it by the grace window, so TTL back-calculation would overstate the
    remaining session time. Pre-upgrade values are the exception: written
    without the grace window, their TTL is the exact logical expiry, so it is
    used directly.
    """
    # Anonymous users don't have auth tokens.
    if user.is_anonymous:
        return None
    try:
        token = request.cookies.get(FASTAPI_USERS_AUTH_COOKIE_NAME)
        if not token:
            logger.debug("No auth token cookie found")
            return None

        # no-direct-redis: allow session store for AUTH_BACKEND=redis
        redis = get_raw_redis_client()
        redis_key = REDIS_AUTH_KEY_PREFIX + token
        raw_value = redis.get(redis_key)
        result = classify_session_token_value(cast(str | bytes | None, raw_value))
        if isinstance(result, SessionRejection):
            logger.error(
                "Token of authenticated request is not live in Redis: %s",
                result.reason.value,
            )
            return None

        if result.issued_at is None:
            ttl = cast(int, redis.ttl(redis_key))
            if ttl <= 0:
                return None
            return datetime.now(timezone.utc) + timedelta(seconds=ttl)

        return result.expires_at

    except Exception as e:
        logger.error("Error retrieving token expiration from Redis: %s", e)
        return None


def get_current_token_creation_postgres(
    user: User, db_session: Session
) -> datetime | None:
    # Anonymous users don't have auth tokens
    if user.is_anonymous:
        return None

    access_token = get_latest_access_token_for_user(user.id, db_session)
    if access_token:
        return access_token.created_at
    else:
        logger.error("No AccessToken found for user")
        return None


def get_current_token_creation_jwt(user: User, request: Request) -> datetime | None:
    """Extract token creation time from the ``iat`` claim of a JWT cookie."""
    if user.is_anonymous:
        return None

    token = request.cookies.get(FASTAPI_USERS_AUTH_COOKIE_NAME)
    if not token:
        return None

    try:
        payload = jwt.decode(
            token,
            USER_AUTH_SECRET,
            algorithms=["HS256"],
            audience=["fastapi-users:auth"],
        )
        iat = payload.get("iat")
        if iat is None:
            return None
        return datetime.fromtimestamp(iat, tz=timezone.utc)
    except jwt.PyJWTError:
        logger.error("Failed to decode JWT for iat claim")
        return None


def _get_token_expires_at(
    user: User, request: Request, db_session: Session
) -> datetime | None:
    if AUTH_BACKEND == AuthBackend.REDIS:
        return get_current_auth_token_expiry_redis(user, request)

    if AUTH_BACKEND == AuthBackend.JWT:
        token_created_at = get_current_token_creation_jwt(user, request)
    else:
        token_created_at = get_current_token_creation_postgres(user, db_session)
    if token_created_at is None:
        return None
    return token_created_at + timedelta(seconds=SESSION_EXPIRE_TIME_SECONDS)


@router.get("/me/permissions", tags=PUBLIC_API_TAGS)
def get_current_user_permissions(
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> UserPermissionsResponse:
    return UserPermissionsResponse(
        permissions=sorted(p.value for p in get_effective_permissions(user)),
        is_manager=user.is_group_manager,
        managed_group_ids=sorted(get_scoped_groups(user, db_session)),
    )


@router.get("/me", tags=PUBLIC_API_TAGS, dependencies=[Depends(scope_exempt)])
def verify_user_logged_in(
    request: Request,
    response: Response,
    user: User | None = Depends(optional_user),
    db_session: Session = Depends(get_session),
) -> UserInfo:
    tenant_id = get_current_tenant_id()

    # User can be None if not authenticated.
    # We use optional_user to allow unverified users to access this endpoint.
    if user is None:
        if anonymous_user_enabled(tenant_id=tenant_id):
            store = get_kv_store()
            # A browser that still carries a signed-out user's cookie follows
            # the workspace default like any other anonymous visitor.
            set_preference_cookie(
                request,
                response,
                NEXT_LOCALE_COOKIE_NAME,
                resolve_user_language(None),
            )
            anonymous_preferences = fetch_user_preferences(
                get_anonymous_user(), db_session
            )
            set_appearance_cookie(request, response, anonymous_preferences)
            clear_unrecognized_session_cookie(response)
            return fetch_anonymous_user_info(store, anonymous_preferences)
        session_rejection_error = build_session_rejection_error()
        if session_rejection_error is not None:
            raise session_rejection_error
        raise BasicAuthenticationError(detail="Unauthorized")

    if user.oidc_expiry and user.oidc_expiry < datetime.now(timezone.utc):
        raise BasicAuthenticationError(
            detail="Access denied. User's OIDC token has expired.",
        )

    token_expires_at = _get_token_expires_at(user, request, db_session)
    track_oidc = get_security_settings().track_external_idp_expiry
    # When OIDC tracking is enabled, cap expiry at the IdP token's lifetime.
    # Guard against stale oidc_expiry from a previous OIDC session (same comment
    # as the old track_external_idp_expiry guard in UserInfo.from_model).
    oidc_expiry = user.oidc_expiry if track_oidc else None
    if oidc_expiry is not None:
        token_expires_at = (
            min(token_expires_at, oidc_expiry)
            if token_expires_at is not None
            else oidc_expiry
        )

    team_name: str | None
    new_tenant: TenantSnapshot | None = None
    tenant_invitation: TenantSnapshot | None = None

    # Service-account (API key) emails are synthetic with no UserTenantMapping row,
    # so get_tenant_id_for_email raises. An API key belongs only to its own tenant.
    if MULTI_TENANT and user.account_type == AccountType.SERVICE_ACCOUNT:
        team_name = tenant_id
    else:
        team_name = fetch_ee_implementation_or_noop(
            "onyx.db.user_tenant_mapping", "get_tenant_id_for_email", None
        )(user.email)

        if MULTI_TENANT:
            if team_name != tenant_id:
                user_count = fetch_ee_implementation_or_noop(
                    "onyx.db.user_tenant_mapping", "get_tenant_count", None
                )(team_name)
                new_tenant = TenantSnapshot(
                    tenant_id=team_name, number_of_users=user_count
                )

            tenant_invitation = fetch_ee_implementation_or_noop(
                "onyx.db.user_tenant_mapping", "get_tenant_invitation", None
            )(user.email)

    super_users_list = cast(
        list[str],
        fetch_versioned_implementation_with_fallback(
            "onyx.configs.app_configs",
            "SUPER_USERS",
            [],
        ),
    )
    # The memories of a key that keeps its chats private could show what
    # another holder of the key asked, and their sources name those chats.
    key_scope = fetch_api_key_chat_scope(db_session, user)
    if key_scope is not None and key_scope.keeps_history_private:
        memories: list[MemoryFile] = []
    else:
        sources = list_memory_line_sources(user.id, db_session)
        memories = [
            MemoryFile(
                path=f.path,
                content=f.memory_text,
                updated_at=f.updated_at,
                sources=sources.get(f.path, []),
            )
            for f in list_memory_files(user.id, db_session)
        ]

    preferences = fetch_user_preferences(user, db_session)
    user_info = UserInfo.from_model(
        user,
        preferences,
        token_expires_at=token_expires_at,
        is_cloud_superuser=user.email in super_users_list,
        team_name=team_name,
        tenant_id=tenant_id if MULTI_TENANT else None,
        tenant_info=TenantInfo(
            new_tenant=new_tenant,
            invitation=tenant_invitation,
        ),
        memories=memories,
        effective_permissions=sorted(p.value for p in get_effective_permissions(user)),
    )
    user_info.preferences = user_info.preferences.model_copy(
        update=effective_theme_colors(preferences).model_dump()
    )

    set_preference_cookie(
        request,
        response,
        NEXT_LOCALE_COOKIE_NAME,
        resolve_user_language(preferences.language),
    )
    set_appearance_cookie(request, response, preferences)

    return user_info


"""APIs to adjust user preferences"""


class TemperatureDefaultRequest(BaseModel):
    """The user's own default temperature. Null clears it."""

    temperature_default: float | None = None

    @field_validator("temperature_default")
    @classmethod
    def _validate_temperature(cls, value: float | None) -> float | None:
        if value is not None and not 0 <= value <= 2:
            raise OnyxError(
                OnyxErrorCode.BAD_REQUEST,
                f"temperature_default must be between 0 and 2, got {value}",
            )
        return value


@router.patch("/temperature-default")
def update_user_temperature_default_api(
    request: TemperatureDefaultRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    upsert_user_preferences__no_commit(
        db_session, user.id, temperature_default=request.temperature_default
    )
    db_session.commit()


class ReasoningEffortDefaultRequest(BaseModel):
    """The user's own default reasoning effort. Null clears it."""

    reasoning_effort_default: ReasoningEffort | None = None

    @field_validator("reasoning_effort_default", mode="before")
    @classmethod
    def _validate_reasoning_effort(cls, value: Any) -> Any:
        if value is None:
            return value
        try:
            return parse_user_selectable_reasoning_effort(
                value.value if isinstance(value, ReasoningEffort) else value
            )
        except ValueError as e:
            raise OnyxError(OnyxErrorCode.BAD_REQUEST, str(e))


@router.patch("/reasoning-effort-default")
def update_user_reasoning_effort_default_api(
    request: ReasoningEffortDefaultRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    upsert_user_preferences__no_commit(
        db_session, user.id, reasoning_effort_default=request.reasoning_effort_default
    )
    db_session.commit()


@router.patch("/temperature-override-enabled")
def update_user_temperature_override_enabled_api(
    temperature_override_enabled: bool,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    upsert_user_preferences__no_commit(
        db_session, user.id, temperature_override_enabled=temperature_override_enabled
    )
    db_session.commit()


class ChosenDefaultModelRequest(BaseModel):
    default_model: str | None = None


@router.patch("/paste-as-tile")
def update_user_paste_as_tile_api(
    paste_as_tile: bool,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    upsert_user_preferences__no_commit(db_session, user.id, paste_as_tile=paste_as_tile)
    db_session.commit()


@router.patch("/interrupt-on-send")
def update_user_interrupt_on_send_api(
    interrupt_on_send: bool,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    upsert_user_preferences__no_commit(
        db_session, user.id, interrupt_on_send=interrupt_on_send
    )
    db_session.commit()


@router.patch("/auto-scroll")
def update_user_auto_scroll_api(
    request: AutoScrollRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    upsert_user_preferences__no_commit(
        db_session, user.id, auto_scroll=request.auto_scroll
    )
    db_session.commit()


@router.patch("/user/theme-preference")
def update_user_theme_preference_api(
    request: ThemePreferenceRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    upsert_user_preferences__no_commit(
        db_session, user.id, theme_preference=request.theme_preference
    )
    db_session.commit()


PREFERENCE_COOKIE_MAX_AGE_SECONDS = 365 * 24 * 60 * 60


def set_preference_cookie(
    request: Request, response: Response, key: str, value: str
) -> None:
    """Set a cookie that the Next.js server layout reads to render a saved
    preference on first paint. The backend owns these cookies and the client
    never writes them. A cookie the browser already holds is not re-sent."""
    if request.cookies.get(key) == value:
        return
    response.set_cookie(
        key=key,
        value=value,
        max_age=PREFERENCE_COOKIE_MAX_AGE_SECONDS,
        path="/",
        secure=WEB_DOMAIN.startswith("https"),
        httponly=True,
        samesite="lax",
    )


@router.patch("/user/language")
def update_user_language_api(
    body: LanguageRequest,
    request: Request,
    response: Response,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    language: str | None = body.language.value if body.language else None
    upsert_user_preferences__no_commit(db_session, user.id, language=language)
    db_session.commit()
    set_preference_cookie(
        request, response, NEXT_LOCALE_COOKIE_NAME, resolve_user_language(language)
    )


def theme_colors_of(preferences: UserPreferencesModel) -> ThemeColors:
    return ThemeColors(
        theme_base_color=preferences.theme_base_color,
        theme_accent_color=preferences.theme_accent_color,
        theme_contrast=preferences.theme_contrast,
    )


def user_theme_colors_allowed() -> bool:
    """The admin's switch on the theme page; off without the EE settings."""
    settings = fetch_ee_implementation_or_noop(
        "onyx.server.enterprise_settings.store", "load_settings", None
    )()
    return settings is not None and settings.allow_user_theme_colors


def effective_theme_colors(preferences: UserPreferencesModel) -> ThemeColors:
    # Below Enterprise, or with the admin's switch off, the saved colors stay
    # stored but do not apply.
    if tier_at_least(get_current_tier(), Tier.ENTERPRISE) and (
        user_theme_colors_allowed()
    ):
        return theme_colors_of(preferences)
    return ThemeColors()


def set_appearance_cookie(
    request: Request, response: Response, preferences: UserPreferencesModel
) -> None:
    """The value is a form-encoded query string, percent-encoded once more so
    it stays a plain cookie value (web/src/lib/appearance/preferences.ts reads it)."""
    fields: dict[str, str | int] = {
        "interface_font": preferences.interface_font.value,
        "response_font": preferences.response_font.value,
        "motion": preferences.motion.value,
    }
    fields.update(effective_theme_colors(preferences).model_dump(exclude_none=True))
    set_preference_cookie(
        request, response, APPEARANCE_COOKIE_NAME, quote(urlencode(fields))
    )


@router.patch("/user/appearance")
def update_user_appearance_api(
    body: AppearanceRequest,
    request: Request,
    response: Response,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    upsert_user_preferences__no_commit(
        db_session, user.id, **body.model_dump(exclude_none=True)
    )
    db_session.commit()
    set_appearance_cookie(request, response, fetch_user_preferences(user, db_session))


@router.patch("/user/theme-colors")
def update_user_theme_colors_api(
    body: ThemeColors,
    request: Request,
    response: Response,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    saved = theme_colors_of(fetch_user_preferences(user, db_session))
    if body != saved:
        if not tier_at_least(get_current_tier(), Tier.ENTERPRISE):
            raise OnyxError(
                OnyxErrorCode.FEATURE_NOT_AVAILABLE,
                "Theme settings require the Enterprise plan.",
            )
        if not user_theme_colors_allowed():
            raise OnyxError(
                OnyxErrorCode.FEATURE_NOT_AVAILABLE,
                "An admin has not allowed users to set their own theme colors.",
            )
    upsert_user_preferences__no_commit(db_session, user.id, **body.model_dump())
    db_session.commit()
    set_appearance_cookie(request, response, fetch_user_preferences(user, db_session))


@router.patch("/user/chat-background")
def update_user_chat_background_api(
    request: ChatBackgroundRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    upsert_user_preferences__no_commit(
        db_session, user.id, chat_background=request.chat_background
    )
    db_session.commit()


@router.patch("/user/default-app-mode")
def update_user_default_app_mode_api(
    request: DefaultAppModeRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    upsert_user_preferences__no_commit(
        db_session, user.id, default_app_mode=request.default_app_mode
    )
    db_session.commit()


@router.patch("/user/default-browser")
def update_user_default_browser_api(
    request: DefaultBrowserRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    upsert_user_preferences__no_commit(
        db_session, user.id, default_browser=request.default_browser
    )
    db_session.commit()


@router.patch("/user/default-model")
def update_user_default_model_api(
    request: ChosenDefaultModelRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    upsert_user_preferences__no_commit(
        db_session, user.id, default_model=request.default_model
    )
    db_session.commit()


@router.patch("/user/personalization")
def update_user_personalization_api(
    request: PersonalizationUpdateRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    profile = request.model_dump(
        include={"name", "preferred_name", "role"}, by_alias=True, exclude_none=True
    )
    if "preferred_name" in profile:
        profile["preferred_name"] = profile["preferred_name"].strip() or None
    # Runs first: it rejects the shared anonymous account before any write.
    upsert_user_preferences__no_commit(
        db_session,
        user.id,
        **request.model_dump(
            include={
                "use_memories",
                "enable_memory_tool",
                "search_past_chats",
                "user_preferences",
            },
            by_alias=True,
            exclude_none=True,
        ),
    )
    update_user_profile__no_commit(db_session, user.id, **profile)
    db_session.commit()


@router.post("/user/profile-image")
def upload_user_profile_image(
    file: UploadFile,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> UserProfileImageResponse:
    upload = read_upload_within_limit(
        file, MAX_PROFILE_IMAGE_UPLOAD_BYTES, "Profile photo"
    )
    file_id = get_default_file_store().save_file(
        content=io.BytesIO(normalize_profile_image(upload)),
        display_name=f"profile-image-{user.id}",
        file_origin=FileOrigin.USER_PROFILE_IMAGE,
        file_type=PROFILE_IMAGE_MIME_TYPE,
    )
    try:
        previous_file_id = replace_user_profile_image_file_id(
            user.id, file_id, db_session
        )
    except Exception:
        delete_files_best_effort([file_id], "profile photo upload")
        raise
    if previous_file_id:
        delete_files_best_effort([previous_file_id], "profile photo upload")
    return UserProfileImageResponse(profile_image_file_id=file_id)


@router.delete("/user/profile-image")
def delete_user_profile_image(
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    previous_file_id = replace_user_profile_image_file_id(user.id, None, db_session)
    if previous_file_id:
        delete_files_best_effort([previous_file_id], "profile photo delete")


@router.get("/user/{user_id}/profile-image")
def get_user_profile_image(
    user_id: UUID,
    request: Request,
    _: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> Response:
    # Every failure is a 404, so callers cannot probe which users exist.
    profile_user = fetch_user_by_id(db_session, user_id)
    file_id = profile_user.profile_image_file_id if profile_user else None
    if not file_id:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Profile photo not found")

    # Serve only files that the upload route stored.
    file_record = get_filerecord_by_file_id_optional(file_id, db_session)
    if file_record is None or file_record.file_origin != FileOrigin.USER_PROFILE_IMAGE:
        logger.warning(
            "User %s references profile photo %s with no matching profile file record",
            user_id,
            file_id,
        )
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Profile photo not found")

    # The client URL carries the file id, so a new photo is a new URL.
    etag = f'"{file_id}-{RESPONSE_POLICY_VERSION}"'
    cache_headers = {
        "Cache-Control": "private, max-age=31536000, immutable",
        "ETag": etag,
        "Vary": "Cookie",
    }
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=cache_headers)

    media_type, security_headers = resolve_inline_disposition(
        file_record.file_type, inline_types=INLINE_SAFE_IMAGE_MIME_TYPES
    )
    return StreamingResponse(
        get_default_file_store().read_file(file_id, mode="b"),
        media_type=media_type,
        headers={**cache_headers, **security_headers},
    )


@router.patch("/user/pinned-assistants")
def set_pinned_personas_api(
    request: ReorderPinnedAssistantsRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> PinnedAssistantsResponse:
    saved = set_pinned_personas(
        db_session=db_session, user=user, persona_ids=request.ordered_assistant_ids
    )
    return PinnedAssistantsResponse(ordered_assistant_ids=saved)


class ChosenAssistantsRequest(BaseModel):
    chosen_assistants: list[int]


@router.patch("/user/assistant-list/update/{assistant_id}")
def update_user_assistant_visibility_api(
    assistant_id: int,
    show: bool,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    preferences = fetch_user_preferences(user, db_session)
    # Copies, so the loaded row is never changed in place.
    visible_assistants = list(preferences.visible_assistants)
    hidden_assistants = list(preferences.hidden_assistants)
    added_to, removed_from = (
        (visible_assistants, hidden_assistants)
        if show
        else (hidden_assistants, visible_assistants)
    )
    if assistant_id not in added_to:
        added_to.append(assistant_id)
    if assistant_id in removed_from:
        removed_from.remove(assistant_id)
    chosen_assistants = (
        None
        if preferences.chosen_assistants is None
        else [*preferences.chosen_assistants, assistant_id]
    )
    upsert_user_preferences__no_commit(
        db_session,
        user.id,
        hidden_assistants=hidden_assistants,
        visible_assistants=visible_assistants,
        chosen_assistants=chosen_assistants,
    )
    db_session.commit()


@router.get("/user/placeholder-values")
def get_placeholder_values_for_user(
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
) -> UserPlaceholderValues:
    """The values that each `{{user.<key>}}` placeholder takes in the
    caller's chats now."""
    return UserPlaceholderValues(values=get_user_placeholder_values(user))


@router.get("/user/assistant/preferences")
def get_user_assistant_preferences(
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> UserSpecificAssistantPreferences | None:
    """Fetch all assistant preferences for the user."""
    assistant_specific_configs = get_all_user_assistant_specific_configs(
        user.id, db_session
    )
    return {
        config.assistant_id: UserSpecificAssistantPreference(
            disabled_tool_ids=config.disabled_tool_ids,
            disabled_integration_ids=config.disabled_integration_ids,
        )
        for config in assistant_specific_configs
    }


@router.patch("/user/assistant/{assistant_id}/preferences")
def update_assistant_preferences_for_user_api(
    assistant_id: int,
    new_assistant_preference: UserSpecificAssistantPreference,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    update_assistant_preferences(
        assistant_id, user.id, new_assistant_preference, db_session
    )
    db_session.commit()


@router.get("/user/files/recent")
def get_recent_files(
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> list[UserFileSnapshot]:
    user_id = user.id
    user_files = fetch_recent_user_files(db_session, user_id)

    return [UserFileSnapshot.from_model(user_file) for user_file in user_files]
