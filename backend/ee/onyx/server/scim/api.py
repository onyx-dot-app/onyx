"""SCIM 2.0 API endpoints (RFC 7644).

This module provides the FastAPI router for SCIM service discovery,
User CRUD, and Group CRUD. Identity providers (Okta, Azure AD) call
these endpoints to provision and manage users and groups.

Service discovery endpoints are unauthenticated — IdPs may probe them
before bearer token configuration is complete. All other endpoints
require a valid SCIM bearer token.
"""

from __future__ import annotations

import re
from typing import Any, NamedTuple
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, Query, Request, Response
from fastapi_users.password import PasswordHelper
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ee.onyx.db.license import (
    acquire_seat_lock,
    check_seat_availability,
    user_counts_toward_seats,
)
from ee.onyx.db.scim import ScimDAL
from ee.onyx.server.scim.auth import ScimAuthError, verify_scim_token
from ee.onyx.server.scim.constants import (
    RESOURCE_TYPES_PATH,
    SCHEMAS_PATH,
    SCIM_PREFIX,
    SERVICE_PROVIDER_CONFIG_PATH,
)
from ee.onyx.server.scim.filtering import parse_scim_filter
from ee.onyx.server.scim.models import (
    SCIM_LIST_RESPONSE_SCHEMA,
    ScimEmail,
    ScimGroupMember,
    ScimGroupResource,
    ScimListResponse,
    ScimMappingFields,
    ScimName,
    ScimPatchOperation,
    ScimPatchRequest,
    ScimPatchResourceValue,
    ScimServiceProviderConfig,
    ScimUserResource,
)
from ee.onyx.server.scim.patch import (
    ScimPatchError,
    apply_group_patch,
    apply_user_patch,
)
from ee.onyx.server.scim.providers.base import (
    ScimProvider,
    get_default_provider,
    serialize_emails,
)
from ee.onyx.server.scim.responses import ScimJSONResponse, scim_error_response
from ee.onyx.server.scim.schema_definitions import (
    ENTERPRISE_USER_SCHEMA_DEF,
    GROUP_RESOURCE_TYPE,
    GROUP_SCHEMA_DEF,
    SERVICE_PROVIDER_CONFIG,
    USER_RESOURCE_TYPE,
    USER_SCHEMA_DEF,
)
from ee.onyx.server.scim.tenant_membership import TenantMembership, tenant_membership
from onyx.auth.invited_users import remove_user_from_invited_users
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import AccountType, GrantSource, Permission
from onyx.db.models import ScimToken, ScimUserMapping, User, UserGroup
from onyx.db.permissions import lock_group_membership
from onyx.db.users import assign_user_to_default_groups__no_commit, user_is_admin
from onyx.db.utils import is_unique_violation
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.utils.audit import (
    AuditAction,
    AuditActor,
    AuditOutcome,
    emit_audit_event,
)
from onyx.utils.logger import setup_logger
from shared_configs.configs import MULTI_TENANT
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()


def _scim_actor(token: ScimToken) -> AuditActor:
    """The ``scim_token:`` prefix keeps this id from colliding with the numeric
    api-key ids that share the same field."""
    return AuditActor(api_key_id=f"scim_token:{token.id}", auth_type="scim")


def _scim_extra(token: ScimToken, **fields: Any) -> dict[str, Any]:
    return {"source": "scim", "scim_token_name": token.name, **fields}


def _emit_scim_group_update(
    token: ScimToken,
    *,
    group_id: int,
    group_name: str,
    previous_name: str,
    added_user_ids: list[UUID],
    removed_user_ids: list[UUID],
) -> None:
    """Both emits are gated on a real change. IdPs re-PUT a group's full state on
    routine reconciliation, so an ungated emit would fire on every no-op sync.
    """
    if group_name != previous_name:
        emit_audit_event(
            AuditAction.USER_GROUP_RENAME,
            AuditOutcome.SUCCESS,
            actor=_scim_actor(token),
            resource_type="user_group",
            resource_id=group_id,
            extra=_scim_extra(token, previous_name=previous_name, new_name=group_name),
        )

    if added_user_ids or removed_user_ids:
        emit_audit_event(
            AuditAction.USER_GROUP_CHANGE,
            AuditOutcome.SUCCESS,
            actor=_scim_actor(token),
            resource_type="user_group",
            resource_id=group_id,
            extra=_scim_extra(
                token,
                group_name=group_name,
                # SCIM refuses reserved names, so it can never reach a default group.
                is_default=False,
                added_user_ids=[str(uid) for uid in added_user_ids],
                removed_user_ids=[str(uid) for uid in removed_user_ids],
            ),
        )


_RESERVED_GROUP_NAMES = frozenset({"Admin", "Basic"})


# NOTE: All URL paths in this router (/ServiceProviderConfig, /ResourceTypes,
# /Schemas, /Users, /Groups) are mandated by the SCIM spec (RFC 7643/7644).
# IdPs like Okta and Azure AD hardcode these exact paths, so they cannot be
# changed to kebab-case.


scim_router = APIRouter(prefix=SCIM_PREFIX, tags=["SCIM"])

_pw_helper = PasswordHelper()


def register_scim_exception_handlers(app: FastAPI) -> None:
    """Register SCIM-specific exception handlers on the FastAPI app.

    Call this after ``app.include_router(scim_router)`` so that auth
    failures from ``verify_scim_token`` return RFC 7644 §3.12 error
    envelopes (with ``schemas`` and ``status`` fields) instead of
    FastAPI's default ``{"detail": "..."}`` format.
    """

    @app.exception_handler(ScimAuthError)
    async def _handle_scim_auth_error(
        _request: Request, exc: ScimAuthError
    ) -> ScimJSONResponse:
        return scim_error_response(exc.status_code, exc.detail)


def _get_provider(
    _token: ScimToken = Depends(verify_scim_token),
) -> ScimProvider:
    """Resolve the SCIM provider for the current request.

    Currently returns OktaProvider for all requests. When multi-provider
    support is added (ENG-3652), this will resolve based on token metadata
    or tenant configuration — no endpoint changes required.
    """
    return get_default_provider()


@scim_router.get(SERVICE_PROVIDER_CONFIG_PATH)
def get_service_provider_config() -> ScimServiceProviderConfig:
    """Advertise supported SCIM features (RFC 7643 §5)."""
    return SERVICE_PROVIDER_CONFIG


@scim_router.get(RESOURCE_TYPES_PATH)
def get_resource_types() -> ScimJSONResponse:
    """List available SCIM resource types (RFC 7643 §6).

    Wrapped in a ListResponse envelope (RFC 7644 §3.4.2) because IdPs
    like Entra ID expect a JSON object, not a bare array.
    """
    resources = [USER_RESOURCE_TYPE, GROUP_RESOURCE_TYPE]
    return ScimJSONResponse(
        content={
            "schemas": [SCIM_LIST_RESPONSE_SCHEMA],
            "totalResults": len(resources),
            "Resources": [
                r.model_dump(exclude_none=True, by_alias=True) for r in resources
            ],
        }
    )


@scim_router.get(SCHEMAS_PATH)
def get_schemas() -> ScimJSONResponse:
    """Return SCIM schema definitions (RFC 7643 §7).

    Wrapped in a ListResponse envelope (RFC 7644 §3.4.2) because IdPs
    like Entra ID expect a JSON object, not a bare array.
    """
    schemas = [USER_SCHEMA_DEF, GROUP_SCHEMA_DEF, ENTERPRISE_USER_SCHEMA_DEF]
    return ScimJSONResponse(
        content={
            "schemas": [SCIM_LIST_RESPONSE_SCHEMA],
            "totalResults": len(schemas),
            "Resources": [s.model_dump(exclude_none=True) for s in schemas],
        }
    )


def _parse_excluded_attributes(raw: str | None) -> set[str]:
    """Parse the ``excludedAttributes`` query parameter (RFC 7644 §3.4.2.5).

    Returns a set of lowercased attribute names to omit from responses.
    """
    if not raw:
        return set()
    return {attr.strip().lower() for attr in raw.split(",") if attr.strip()}


def _apply_exclusions(
    resource: ScimUserResource | ScimGroupResource,
    excluded: set[str],
) -> dict:
    """Serialize a SCIM resource, omitting attributes the IdP excluded.

    RFC 7644 §3.4.2.5 lets the IdP pass ``?excludedAttributes=groups,emails``
    to reduce response payload size. We strip those fields after serialization
    so the rest of the pipeline doesn't need to know about them.
    """
    data = resource.model_dump(exclude_none=True, by_alias=True)
    for attr in excluded:
        keys_to_remove = [k for k in data if k.lower() == attr]
        for k in keys_to_remove:
            del data[k]
    return data


def _check_seat_availability(dal: ScimDAL) -> str | None:
    """Return an error message if seat limit is reached, else None.

    Holds a transaction-scoped advisory lock across the check + the
    caller's write (committed via ``dal.commit()``) so that batched
    Okta / Azure AD provisioning requests cannot each pass the check
    and race past the seat cap.

    Self-hosted only. Cloud bills the seat in ``_take_seat_or_error``.
    """
    if MULTI_TENANT:
        return None
    acquire_seat_lock(dal.session, get_current_tenant_id())
    result = check_seat_availability(dal.session, seats_needed=1)
    if not result.available:
        return result.error_message or "Seat limit reached"
    return None


def _begin_user_write(db_session: Session, token: ScimToken) -> ScimDAL:
    """Requests of one token queue on its row, and that wait has no bound.
    Take the row before the seat lock, whose wait is bounded, so a burst of
    provisioning waits here and does not time out there."""
    dal = ScimDAL(db_session)
    dal.update_token_last_used(token.id)
    dal.flush()
    return dal


def _take_seat_or_error(
    dal: ScimDAL, membership: TenantMembership, user: User, join: bool
) -> ScimJSONResponse | None:
    """Cloud only. ``join`` says that the request made the user active, and
    gives the user a membership row if it has none. Call it after the writes
    that validate the request, so a request that fails validation bills no
    seat."""
    # An inactive user holds no seat, and the request that deactivated it
    # gives the seat back.
    if not user.is_active:
        membership.release_freed_seats(dal.session, user_deactivated=True)
        return None
    try:
        if join:
            membership.join(user.email)
        membership.bill_added_seats(dal.session, user_activated=join)
    except OnyxError as e:
        dal.rollback()
        if e.error_code is OnyxErrorCode.SEAT_LIMIT_EXCEEDED:
            return scim_error_response(403, e.detail)
        return scim_error_response(503, e.detail)
    except Exception:
        dal.rollback()
        logger.exception(
            "Failed to take a seat for a SCIM user: tenant=%s", get_current_tenant_id()
        )
        return scim_error_response(500, "Failed to add the user to the workspace")
    # A row that turned into a pending invitation frees the seat of a user
    # that stays active.
    membership.release_freed_seats(dal.session, user_deactivated=False)
    return None


def _oauth_identities(user: User) -> list[tuple[str, str]]:
    return [(account.oauth_name, account.account_id) for account in user.oauth_accounts]


def _follow_rename_or_error(
    dal: ScimDAL, membership: TenantMembership, user: User, replaced_email: str
) -> ScimJSONResponse | None:
    """Call it after the rename, which holds the user row lock until the
    commit, so two renames of one user move the membership row in order."""
    try:
        membership.move(replaced_email, user.email, _oauth_identities(user))
    except OnyxError as e:
        dal.rollback()
        return scim_error_response(409, e.detail)
    return None


def _retire_invite_of_former_address(replaced_email: str | None) -> None:
    """A consumed invite left under the former address would let that
    address's next holder into an invite-only workspace. The store commits
    apart from the request, so call it after the rename has committed. A
    failure must not fail the request, whose rename has already landed."""
    if not replaced_email:
        return
    try:
        remove_user_from_invited_users(replaced_email)
    except Exception:
        logger.warning(
            "Invite cleanup failed after a SCIM rename: tenant=%s",
            get_current_tenant_id(),
            exc_info=True,
        )


def _commit_or_conflict(
    dal: ScimDAL,
    membership: TenantMembership,
    requested_username: str,
    replaced_email: str | None = None,
) -> ScimJSONResponse | None:
    """Commit the tenant and then the catalog, turning a uniqueness race that
    surfaces at the commit into a SCIM 409. ``replaced_email`` is the address
    that the request renamed the user away from."""
    try:
        dal.commit()
    except IntegrityError as e:
        dal.rollback()
        if any(is_unique_violation(e, c) for c in _PROVISIONING_RACE_CONSTRAINTS):
            return scim_error_response(
                409, f"User with userName {requested_username} already exists"
            )
        raise
    # Between the commits: the rename is durable, and the seat lock still
    # holds back an invite of the former address, which writes its catalog
    # row under that lock before it records the invitation.
    _retire_invite_of_former_address(replaced_email)
    membership.commit()
    return None


def _is_ext_perm_user(user: User) -> bool:
    """Whether *user* is a shadow ``EXT_PERM_USER`` being adopted into SCIM.

    ``EXT_PERM_USER`` accounts are created by external permission sync and do
    not count toward the seat limit. When SCIM adopts one it must be promoted
    to a real STANDARD account — which consumes a seat. Real users
    (BASIC/ADMIN) are left untouched so we never demote an admin.
    """
    return user.account_type == AccountType.EXT_PERM_USER


_ENTRA_TOMBSTONE_PREFIX = re.compile(r"[0-9a-f]{32}", re.IGNORECASE)


def _is_entra_tombstone_rename(current_email: str, new_email: str) -> bool:
    """Whether *new_email* is Entra's soft-delete rename of *current_email*.

    Entra syncs objectId-prefixed values for soft-deleted users. Writing one
    over the email would orphan the account, so callers keep the email.
    """
    match = _ENTRA_TOMBSTONE_PREFIX.match(new_email)
    return (
        match is not None and new_email[match.end() :].lower() == current_email.lower()
    )


def _is_privileged_account(user: User) -> bool:
    """Whether *user* must stay outside an email move's reach, as source or target.

    SSO login associates by email, so the first login for a moved account's
    new address claims it. Provisioning only ever grants basic access, so a
    token must not move an admin or group-manager account — nor adopt one,
    which would put it under IdP control.
    """
    return user_is_admin(user) or user.is_group_manager


class _EmailChange(NamedTuple):
    """Outcome of an email change: the account to update, the email to set
    (None = keep the current one), and whether adoption freed a seat."""

    user: User
    email: str | None
    seat_freed: bool = False


def _primary_email(emails: list[ScimEmail]) -> str | None:
    """The primary (or first) email value, None when absent or blank."""
    if not emails:
        return None
    primary = next((e for e in emails if e.primary), emails[0])
    return primary.value.strip() or None


def _primary_email_or_error(
    emails: list[ScimEmail],
) -> str | None | ScimJSONResponse:
    """Like ``_primary_email``, but a carried-yet-blank value is a 400.

    Persisting a blank list while keeping the login email would make GET
    report an address that no longer matches the account.
    """
    value = _primary_email(emails)
    if value is None and emails:
        return scim_error_response(400, "emails must carry a non-empty value")
    return value


def _validate_username_change(
    dal: ScimDAL, user: User, requested_username: str
) -> ScimJSONResponse | None:
    """Reject a blank userName (400) or one another mapping holds (409).

    userName is a matching attribute, never the login email, so a valid
    change only needs to be recordable on the mapping (the unique index
    would reject a duplicate at the write).
    """
    if not requested_username:
        return scim_error_response(400, "userName must not be empty")
    holder = dal.get_user_mapping_by_scim_username(requested_username)
    if holder and holder.user_id != user.id:
        return scim_error_response(
            409, f"User with userName {requested_username} already exists"
        )
    return None


def _apply_email_change(
    dal: ScimDAL, user: User, requested_email: str
) -> _EmailChange | ScimJSONResponse:
    """Apply an email change, resolving it to the account it describes.

    The email comes from the SCIM ``emails`` attribute, never from userName,
    and callers only invoke this on a changed address. Beyond a plain change:

    - An Entra soft-delete tombstone value never overwrites the email.
    - A change onto another SCIM-managed account's address is a conflict (409).
    - A change onto an address an unmanaged STANDARD account already owns
      adopts that account (mirror of the POST adoption path): the mapping
      moves to it and the stale source account is deactivated. Without this,
      an IdP restoring a user whose address was re-claimed via SSO login
      retries the collision error forever. Only STANDARD targets qualify:
      EXT_PERM shadows fall through so ``reconcile_user_email__no_commit``
      merges them into the changed user, and BOT / service / anonymous
      accounts must never come under IdP control.
    - A move of an admin or group manager account is rejected (403).
    """
    if _is_entra_tombstone_rename(user.email, requested_email):
        logger.info(
            "SCIM email for %s is an Entra soft-delete tombstone; keeping email",
            user.email,
        )
        return _EmailChange(user, None)

    other = dal.get_user_by_email(requested_email)
    if other and other.id != user.id:
        if dal.get_user_mapping_by_user_id(other.id):
            return scim_error_response(
                409, f"User with email {requested_email} already exists"
            )
        if other.account_type == AccountType.STANDARD:
            if _is_privileged_account(other):
                return scim_error_response(
                    403, "Cannot adopt an admin or group manager account"
                )
            # Adoption deactivates the source. An inactive privileged source
            # (deprovisioned, then restored elsewhere) may be adopted away,
            # but an active one must not be disabled through this side door.
            if user.is_active and _is_privileged_account(user):
                return scim_error_response(
                    403, "Cannot move an admin or group manager address"
                )
            mapping = dal.get_user_mapping_by_user_id(user.id)
            if mapping:
                dal.reassign_user_mapping(mapping, other.id)
            seat_freed = user_counts_toward_seats(user)
            dal.deactivate_user(user)
            logger.info(
                "SCIM email change to %s adopted the existing account; "
                "deactivated stale %s",
                requested_email,
                user.email,
            )
            return _EmailChange(other, None, seat_freed)

    if _is_privileged_account(user):
        return scim_error_response(403, "Cannot move an admin or group manager address")

    return _EmailChange(user, requested_email)


# Unique constraints a concurrent provisioning race can trip: the email, the
# provisioned userName, and the one-mapping-per-user key (adoption races).
_PROVISIONING_RACE_CONSTRAINTS = (
    "ix_user_email",
    "uq_scim_user_mapping_scim_username_lower",
    "scim_user_mapping_user_id_key",
)


def _update_user_or_conflict(
    dal: ScimDAL,
    requested_username: str,
    user: User,
    **updates: object,
) -> str | None | ScimJSONResponse:
    """Update the user, turning a uniqueness race into a SCIM 409.

    An email change reconciles rows keyed by the address, which autoflushes
    the pending rename and can hit the email unique index there.

    Returns the address that a rename replaced, as ``ScimDAL.update_user`` does.
    """
    try:
        return dal.update_user(user, **updates)  # ty: ignore[invalid-argument-type]
    except IntegrityError as e:
        dal.rollback()
        if any(is_unique_violation(e, c) for c in _PROVISIONING_RACE_CONSTRAINTS):
            return scim_error_response(
                409, f"User with userName {requested_username} already exists"
            )
        raise


def _sync_or_conflict(
    dal: ScimDAL,
    user_id: UUID,
    external_id: str | None,
    scim_username: str | None,
    fields: ScimMappingFields,
    requested_username: str,
) -> ScimJSONResponse | None:
    """Sync the mapping, turning a uniqueness race into a SCIM 409.

    A rename can slip past the non-locking lookups and hit a unique index
    here, so the flush runs inside the guard.
    """
    try:
        dal.sync_user_external_id(
            user_id,
            external_id,
            scim_username=scim_username,
            fields=fields,
        )
        dal.flush()
    except IntegrityError as e:
        dal.rollback()
        if any(is_unique_violation(e, c) for c in _PROVISIONING_RACE_CONSTRAINTS):
            return scim_error_response(
                409, f"User with userName {requested_username} already exists"
            )
        raise
    return None


def _patch_sets_attr(operations: list[ScimPatchOperation], attr: str) -> bool:
    """Whether a PATCH carries *attr*, by path or path-less resource value.

    Mirrors ``_apply_user_replace``: path-less values may carry attributes
    under any key casing (``extra="allow"``), so inspect the dumped keys, not
    the canonical field. Filtered paths like ``emails[...]`` count as set.
    """
    for op in operations:
        path = (op.path or "").lower()
        if path == attr or path.startswith(f"{attr}["):
            return True
        if not path and isinstance(op.value, ScimPatchResourceValue):
            if any(
                key.lower() == attr for key in op.value.model_dump(exclude_unset=True)
            ):
                return True
    return False


def _assign_default_groups_or_error(
    dal: ScimDAL,
    db_session: Session,
    user: User,
    email: str,
    is_admin: bool = False,
) -> ScimJSONResponse | None:
    """Assign *user* to the Basic/Admin default group, or return a SCIM error.

    Two distinct failure modes are handled:
    - A concurrent provisioning request already committed the same user, so the
      pending user INSERT is deferred and its ``ix_user_email`` unique violation
      surfaces here via autoflush rather than at ``add_user``. That specific race
      is expected — rolled back and surfaced as a clean 409, matching the
      ``add_user`` fast-path.
    - Any other failure (e.g. ``RuntimeError`` for a missing default group, or an
      unrelated integrity error such as a FK violation) is rolled back and
      surfaced as a structured SCIM 500 with a full traceback.

    Returns the error response on failure, else ``None``.
    """
    try:
        assign_user_to_default_groups__no_commit(db_session, user, is_admin=is_admin)
    except Exception as e:
        dal.rollback()
        # Only provisioning races are expected, benign 409s. Every other
        # failure stays a 500 so real backend faults aren't masked as
        # "already exists".
        if isinstance(e, IntegrityError) and any(
            is_unique_violation(e, c) for c in _PROVISIONING_RACE_CONSTRAINTS
        ):
            logger.info(
                "SCIM user %s already exists (concurrent provisioning); returning 409",
                email,
            )
            return scim_error_response(409, f"User with email {email} already exists")
        logger.exception("Failed to assign SCIM user %s to default groups", email)
        return scim_error_response(
            500, f"Failed to assign user {email} to default group"
        )
    return None


def _fetch_user_or_404(user_id: str, dal: ScimDAL) -> User | ScimJSONResponse:
    """Parse *user_id* as UUID, look up the user, or return a 404 error."""
    try:
        uid = UUID(user_id)
    except ValueError:
        return scim_error_response(404, f"User {user_id} not found")
    user = dal.get_user(uid)
    if not user:
        return scim_error_response(404, f"User {user_id} not found")
    return user


def _scim_name_to_str(name: ScimName | None) -> str | None:
    """Extract a display name string from a SCIM name object.

    Returns None if no name is provided, so the caller can decide
    whether to update the user's personal_name.
    """
    if not name:
        return None
    # If the client explicitly provides ``formatted``, prefer it — the client
    # knows what display string it wants. Otherwise build from components.
    if name.formatted:
        return name.formatted
    parts = " ".join(part for part in [name.givenName, name.familyName] if part)
    return parts or None


def _scim_resource_response(
    resource: ScimUserResource | ScimGroupResource | ScimListResponse,
    status_code: int = 200,
) -> ScimJSONResponse:
    """Serialize a SCIM resource as ``application/scim+json``."""
    content = resource.model_dump(exclude_none=True, by_alias=True)
    return ScimJSONResponse(
        status_code=status_code,
        content=content,
    )


def _build_list_response(
    resources: list[ScimUserResource | ScimGroupResource],
    total: int,
    start_index: int,
    count: int,
    excluded: set[str] | None = None,
) -> ScimListResponse | ScimJSONResponse:
    """Build a SCIM list response, optionally applying attribute exclusions.

    RFC 7644 §3.4.2.5 — IdPs may request certain attributes be omitted via
    the ``excludedAttributes`` query parameter.
    """
    if excluded:
        envelope = ScimListResponse(
            totalResults=total,
            startIndex=start_index,
            itemsPerPage=count,
        )
        data = envelope.model_dump(exclude_none=True)
        data["Resources"] = [_apply_exclusions(r, excluded) for r in resources]
        return ScimJSONResponse(content=data)

    return _scim_resource_response(
        ScimListResponse(
            totalResults=total,
            startIndex=start_index,
            itemsPerPage=count,
            Resources=resources,
        )
    )


def _extract_enterprise_fields(
    resource: ScimUserResource,
) -> tuple[str | None, str | None]:
    """Extract department and manager from enterprise extension."""
    ext = resource.enterprise_extension
    if not ext:
        return None, None
    department = ext.department
    manager = ext.manager.value if ext.manager else None
    return department, manager


def _mapping_to_fields(
    mapping: ScimUserMapping | None,
) -> ScimMappingFields | None:
    """Extract round-trip fields from a SCIM user mapping."""
    if not mapping:
        return None
    return ScimMappingFields(
        department=mapping.department,
        manager=mapping.manager,
        given_name=mapping.given_name,
        family_name=mapping.family_name,
        scim_emails_json=mapping.scim_emails_json,
    )


def _fields_from_resource(resource: ScimUserResource) -> ScimMappingFields:
    """Build mapping fields from an incoming SCIM user resource."""
    department, manager = _extract_enterprise_fields(resource)
    return ScimMappingFields(
        department=department,
        manager=manager,
        given_name=resource.name.givenName if resource.name else None,
        family_name=resource.name.familyName if resource.name else None,
        scim_emails_json=serialize_emails(resource.emails),
    )


# ---------------------------------------------------------------------------
# User CRUD (RFC 7644 §3)
# ---------------------------------------------------------------------------


@scim_router.get("/Users", response_model=None)
def list_users(
    filter: str | None = Query(None),
    excludedAttributes: str | None = None,
    startIndex: int = Query(1, ge=1),
    count: int = Query(100, ge=0, le=500),
    _token: ScimToken = Depends(verify_scim_token),
    provider: ScimProvider = Depends(_get_provider),
    db_session: Session = Depends(get_session),
) -> ScimListResponse | ScimJSONResponse:
    """List users with optional SCIM filter and pagination."""
    dal = ScimDAL(db_session)
    dal.update_token_last_used(_token.id)
    dal.commit()

    try:
        scim_filter = parse_scim_filter(filter)
    except ValueError as e:
        return scim_error_response(400, str(e))

    try:
        users_with_mappings, total = dal.list_users(scim_filter, startIndex, count)
    except ValueError as e:
        return scim_error_response(400, str(e))

    user_groups_map = dal.get_users_groups_batch([u.id for u, _ in users_with_mappings])
    resources: list[ScimUserResource | ScimGroupResource] = [
        provider.build_user_resource(
            user,
            mapping.external_id if mapping else None,
            groups=user_groups_map.get(user.id, []),
            scim_username=mapping.scim_username if mapping else None,
            fields=_mapping_to_fields(mapping),
        )
        for user, mapping in users_with_mappings
    ]

    return _build_list_response(
        resources,
        total,
        startIndex,
        count,
        excluded=_parse_excluded_attributes(excludedAttributes),
    )


@scim_router.get("/Users/{user_id}", response_model=None)
def get_user(
    user_id: str,
    excludedAttributes: str | None = None,
    _token: ScimToken = Depends(verify_scim_token),
    provider: ScimProvider = Depends(_get_provider),
    db_session: Session = Depends(get_session),
) -> ScimUserResource | ScimJSONResponse:
    """Get a single user by ID."""
    dal = ScimDAL(db_session)
    dal.update_token_last_used(_token.id)
    dal.commit()

    result = _fetch_user_or_404(user_id, dal)
    if isinstance(result, ScimJSONResponse):
        return result
    user = result

    mapping = dal.get_user_mapping_by_user_id(user.id)

    resource = provider.build_user_resource(
        user,
        mapping.external_id if mapping else None,
        groups=dal.get_user_groups(user.id),
        scim_username=mapping.scim_username if mapping else None,
        fields=_mapping_to_fields(mapping),
    )

    # RFC 7644 §3.4.2.5 — IdP may request certain attributes be omitted
    excluded = _parse_excluded_attributes(excludedAttributes)
    if excluded:
        return ScimJSONResponse(content=_apply_exclusions(resource, excluded))

    return _scim_resource_response(resource)


@scim_router.post("/Users", status_code=201, response_model=None)
def create_user(
    user_resource: ScimUserResource,
    _token: ScimToken = Depends(verify_scim_token),
    provider: ScimProvider = Depends(_get_provider),
    db_session: Session = Depends(get_session),
) -> ScimUserResource | ScimJSONResponse:
    """Create a new user from a SCIM provisioning request."""
    dal = _begin_user_write(db_session, _token)
    with tenant_membership() as membership:
        return _create_user(user_resource, dal, provider, db_session, membership)


def _create_user(
    user_resource: ScimUserResource,
    dal: ScimDAL,
    provider: ScimProvider,
    db_session: Session,
    membership: TenantMembership,
) -> ScimUserResource | ScimJSONResponse:
    scim_username = user_resource.userName.strip()
    if not scim_username:
        return scim_error_response(400, "userName must not be empty")
    # The login email comes from the emails attribute. userName is only the
    # matching attribute and merely seeds the email when emails is absent.
    seed_email = _primary_email_or_error(user_resource.emails)
    if isinstance(seed_email, ScimJSONResponse):
        return seed_email
    email = seed_email or scim_username
    external_id: str | None = user_resource.externalId
    fields: ScimMappingFields = _fields_from_resource(user_resource)

    if dal.get_user_mapping_by_scim_username(scim_username):
        return scim_error_response(
            409, f"User with userName {scim_username} already exists"
        )

    existing_user = dal.get_user_by_email(email)
    if existing_user:
        existing_mapping = dal.get_user_mapping_by_user_id(existing_user.id)
        if existing_mapping:
            return scim_error_response(409, f"User with email {email} already exists")

        promote = _is_ext_perm_user(existing_user)
        reactivating = not existing_user.is_active
        if user_resource.active and (reactivating or promote):
            seat_error = _check_seat_availability(dal)
            if seat_error:
                return scim_error_response(403, seat_error)

        personal_name = _scim_name_to_str(user_resource.name)
        dal.update_user(
            existing_user,
            is_active=user_resource.active,
            promote_to_standard=promote,
            **({"personal_name": personal_name} if personal_name else {}),
        )

        try:
            dal.create_user_mapping(
                external_id=external_id,
                user_id=existing_user.id,
                scim_username=scim_username,
                fields=fields,
            )
        except IntegrityError:
            dal.rollback()
            return scim_error_response(
                409, f"User with email {email} already has a SCIM mapping"
            )

        error = _take_seat_or_error(dal, membership, existing_user, join=True)
        if error:
            return error

        # A promoted shadow user is now a real STANDARD account and must land
        # in the Basic default group like any net-new SCIM user (the shadow
        # EXT_PERM_USER role made this a no-op before). After the billing
        # call, so the group membership lock is not held across it.
        if promote:
            error = _assign_default_groups_or_error(
                dal, db_session, existing_user, email
            )
            if error:
                return error

        error = _commit_or_conflict(dal, membership, scim_username)
        if error:
            return error

        return _scim_resource_response(
            provider.build_user_resource(
                existing_user,
                external_id,
                scim_username=scim_username,
                fields=fields,
            ),
            status_code=201,
        )

    # Self-hosted checks the seat here only for a net-new user, because an
    # adopted active user already holds one. Cloud counts a user only once it
    # has a membership row, so there an adoption can take a seat too.
    seat_error = _check_seat_availability(dal)
    if seat_error:
        return scim_error_response(403, seat_error)

    personal_name = _scim_name_to_str(user_resource.name)
    user = User(
        email=email,
        hashed_password=_pw_helper.hash(_pw_helper.generate()),
        account_type=AccountType.STANDARD,
        is_active=user_resource.active,
        is_verified=True,
        personal_name=personal_name,
    )

    try:
        dal.add_user(user)
    except IntegrityError:
        dal.rollback()
        return scim_error_response(409, f"User with email {email} already exists")

    # Always create a SCIM mapping so that the user is marked as
    # SCIM-managed. externalId may be None (RFC 7643 says it's optional).
    try:
        dal.create_user_mapping(
            external_id=external_id,
            user_id=user.id,
            scim_username=scim_username,
            fields=fields,
        )
    except IntegrityError:
        dal.rollback()
        return scim_error_response(
            409, f"User with email {email} already has a SCIM mapping"
        )

    # Before default group assignment, so the group membership lock is not held
    # across the billing call.
    error = _take_seat_or_error(dal, membership, user, join=True)
    if error:
        return error

    # Assign user to default group BEFORE commit so everything is atomic.
    # If this fails, the entire user creation rolls back and IdP can retry.
    error = _assign_default_groups_or_error(dal, db_session, user, email)
    if error:
        return error

    error = _commit_or_conflict(dal, membership, scim_username)
    if error:
        return error

    return _scim_resource_response(
        provider.build_user_resource(
            user,
            external_id,
            scim_username=scim_username,
            fields=fields,
        ),
        status_code=201,
    )


@scim_router.put("/Users/{user_id}", response_model=None)
def replace_user(
    user_id: str,
    user_resource: ScimUserResource,
    _token: ScimToken = Depends(verify_scim_token),
    provider: ScimProvider = Depends(_get_provider),
    db_session: Session = Depends(get_session),
) -> ScimUserResource | ScimJSONResponse:
    """Replace a user entirely (RFC 7644 §3.5.1)."""
    dal = _begin_user_write(db_session, _token)
    with tenant_membership() as membership:
        return _replace_user(
            user_id, user_resource, dal, provider, db_session, membership
        )


def _replace_user(
    user_id: str,
    user_resource: ScimUserResource,
    dal: ScimDAL,
    provider: ScimProvider,
    db_session: Session,
    membership: TenantMembership,
) -> ScimUserResource | ScimJSONResponse:
    result = _fetch_user_or_404(user_id, dal)
    if isinstance(result, ScimJSONResponse):
        return result
    user = result

    scim_username = user_resource.userName.strip()
    error = _validate_username_change(dal, user, scim_username)
    if error:
        return error

    # A full replace without emails keeps the address. Passing the current
    # email through still re-runs reconciliation (EXT_PERM shadow merging).
    put_email = _primary_email_or_error(user_resource.emails)
    if isinstance(put_email, ScimJSONResponse):
        return put_email
    requested_email = put_email or user.email
    new_email: str | None = requested_email
    seat_freed = False
    if requested_email.lower() != user.email.lower():
        resolved = _apply_email_change(dal, user, requested_email)
        if isinstance(resolved, ScimJSONResponse):
            return resolved
        user, new_email, seat_freed = resolved

    # Handle activation (need seat check) / deactivation. Promoting a shadow
    # EXT_PERM_USER also consumes a seat, so self-heal any that the IdP
    # re-syncs after being adopted while still in the shadow role. An adoption
    # that deactivated an active source is seat-neutral on self-hosted, so no
    # check. Cloud bills from the seat count after the write.
    promote = _is_ext_perm_user(user)
    is_reactivation = user_resource.active and not user.is_active
    if user_resource.active and (is_reactivation or promote) and not seat_freed:
        seat_error = _check_seat_availability(dal)
        if seat_error:
            return scim_error_response(403, seat_error)

    personal_name = _scim_name_to_str(user_resource.name)

    replaced_email = _update_user_or_conflict(
        dal,
        scim_username,
        user,
        email=new_email,
        is_active=user_resource.active,
        personal_name=personal_name,
        promote_to_standard=promote,
    )
    if isinstance(replaced_email, ScimJSONResponse):
        return replaced_email
    if replaced_email:
        error = _follow_rename_or_error(dal, membership, user, replaced_email)
        if error:
            return error

    new_external_id = user_resource.externalId
    fields = _fields_from_resource(user_resource)
    error = _sync_or_conflict(
        dal, user.id, new_external_id, scim_username, fields, scim_username
    )
    if error:
        return error
    error = _take_seat_or_error(dal, membership, user, join=is_reactivation or promote)
    if error:
        return error

    # Reconcile default-group membership on reactivation or promotion — a
    # promoted shadow user is now a real account and needs the Basic group.
    # After the billing call, so the group membership lock is not held across it.
    if is_reactivation or promote:
        error = _assign_default_groups_or_error(
            dal, db_session, user, user.email, is_admin=user_is_admin(user)
        )
        if error:
            return error

    error = _commit_or_conflict(dal, membership, scim_username, replaced_email)
    if error:
        return error

    return _scim_resource_response(
        provider.build_user_resource(
            user,
            new_external_id,
            groups=dal.get_user_groups(user.id),
            scim_username=scim_username,
            fields=fields,
        )
    )


@scim_router.patch("/Users/{user_id}", response_model=None)
def patch_user(
    user_id: str,
    patch_request: ScimPatchRequest,
    _token: ScimToken = Depends(verify_scim_token),
    provider: ScimProvider = Depends(_get_provider),
    db_session: Session = Depends(get_session),
) -> ScimUserResource | ScimJSONResponse:
    """Partially update a user (RFC 7644 §3.5.2).

    This is the primary endpoint for user deprovisioning — Okta sends
    ``PATCH {"active": false}`` rather than DELETE.
    """
    dal = _begin_user_write(db_session, _token)
    with tenant_membership() as membership:
        return _patch_user(
            user_id, patch_request, dal, provider, db_session, membership
        )


def _patch_user(
    user_id: str,
    patch_request: ScimPatchRequest,
    dal: ScimDAL,
    provider: ScimProvider,
    db_session: Session,
    membership: TenantMembership,
) -> ScimUserResource | ScimJSONResponse:
    result = _fetch_user_or_404(user_id, dal)
    if isinstance(result, ScimJSONResponse):
        return result
    user = result

    mapping = dal.get_user_mapping_by_user_id(user.id)
    external_id = mapping.external_id if mapping else None
    current_scim_username = mapping.scim_username if mapping else None
    current_fields = _mapping_to_fields(mapping)

    current = provider.build_user_resource(
        user,
        external_id,
        groups=dal.get_user_groups(user.id),
        scim_username=current_scim_username,
        fields=current_fields,
    )

    try:
        patched, ent_data = apply_user_patch(
            patch_request.Operations, current, provider.ignored_patch_paths
        )
    except ScimPatchError as e:
        return scim_error_response(e.status, e.detail)

    requested_username = patched.userName.strip()
    # Act only on attributes the PATCH itself carried. A patch touching other
    # fields must not act on stored values that have drifted.
    sets_username = _patch_sets_attr(patch_request.Operations, "username")
    if sets_username:
        error = _validate_username_change(dal, user, requested_username)
        if error:
            return error

    sets_emails = _patch_sets_attr(patch_request.Operations, "emails")
    new_email: str | None = None
    seat_freed = False
    if sets_emails:
        patched_email = _primary_email_or_error(patched.emails)
        if isinstance(patched_email, ScimJSONResponse):
            return patched_email
        # Act only when the ops changed the primary value. A filtered update
        # of a secondary entry must not move the login email to a drifted
        # stored primary.
        prior_primary = _primary_email(current.emails) or user.email
        if (
            patched_email
            and patched_email.lower() != prior_primary.lower()
            and patched_email.lower() != user.email.lower()
        ):
            resolved = _apply_email_change(dal, user, patched_email)
            if isinstance(resolved, ScimJSONResponse):
                return resolved
            user, new_email, seat_freed = resolved

    # Apply changes back to the DB model. A seat is consumed when the user
    # becomes active (reactivation) or when a shadow EXT_PERM_USER is promoted
    # to a real STANDARD account on re-sync. An adoption that deactivated an
    # active source is seat-neutral on self-hosted, so no check. Cloud bills
    # from the seat count after the write.
    promote = _is_ext_perm_user(user)
    is_reactivation = patched.active and not user.is_active
    if (
        patched.active
        and (patched.active != user.is_active or promote)
        and not seat_freed
    ):
        seat_error = _check_seat_availability(dal)
        if seat_error:
            return scim_error_response(403, seat_error)

    # Record the userName on the mapping only when the PATCH carried it. A
    # nulled collision row must not re-collide via its email fallback.
    new_scim_username = requested_username if sets_username else None

    # If displayName was explicitly patched (different from the original), use
    # it as personal_name directly.  Otherwise, derive from name components.
    personal_name: str | None
    if patched.displayName and patched.displayName != current.displayName:
        personal_name = patched.displayName
    else:
        personal_name = _scim_name_to_str(patched.name)

    replaced_email = _update_user_or_conflict(
        dal,
        requested_username,
        user,
        email=new_email,
        is_active=patched.active if patched.active != user.is_active else None,
        personal_name=personal_name,
        promote_to_standard=promote,
    )
    if isinstance(replaced_email, ScimJSONResponse):
        return replaced_email
    if replaced_email:
        error = _follow_rename_or_error(dal, membership, user, replaced_email)
        if error:
            return error

    cf = current_fields or ScimMappingFields()
    fields = ScimMappingFields(
        department=ent_data.get("department", cf.department),
        manager=ent_data.get("manager", cf.manager),
        given_name=patched.name.givenName if patched.name else cf.given_name,
        family_name=patched.name.familyName if patched.name else cf.family_name,
        # Persist emails only when the PATCH carried them. patched.emails is
        # otherwise the response-side fallback, which must not become stored.
        scim_emails_json=(
            serialize_emails(patched.emails) if sets_emails else cf.scim_emails_json
        ),
    )

    error = _sync_or_conflict(
        dal,
        user.id,
        patched.externalId,
        new_scim_username,
        fields,
        requested_username,
    )
    if error:
        return error
    error = _take_seat_or_error(dal, membership, user, join=is_reactivation or promote)
    if error:
        return error

    # Reconcile default-group membership on reactivation or promotion — a
    # promoted shadow user is now a real account and needs the Basic group.
    # After the billing call, so the group membership lock is not held across it.
    if is_reactivation or promote:
        error = _assign_default_groups_or_error(
            dal, db_session, user, user.email, is_admin=user_is_admin(user)
        )
        if error:
            return error

    error = _commit_or_conflict(dal, membership, requested_username, replaced_email)
    if error:
        return error

    return _scim_resource_response(
        provider.build_user_resource(
            user,
            patched.externalId,
            groups=dal.get_user_groups(user.id),
            scim_username=new_scim_username or current_scim_username,
            fields=fields,
        )
    )


@scim_router.delete("/Users/{user_id}", status_code=204, response_model=None)
def delete_user(
    user_id: str,
    _token: ScimToken = Depends(verify_scim_token),
    db_session: Session = Depends(get_session),
) -> Response | ScimJSONResponse:
    """Delete a user (RFC 7644 §3.6).

    Deactivates the user and removes the SCIM mapping. On cloud it also
    removes the workspace membership, as an admin delete does. Note that Okta
    typically uses PATCH active=false instead of DELETE.
    A second DELETE returns 404 per RFC 7644 §3.6.
    """
    dal = _begin_user_write(db_session, _token)
    with tenant_membership() as membership:
        return _delete_user(user_id, dal, membership)


def _delete_user(
    user_id: str, dal: ScimDAL, membership: TenantMembership
) -> Response | ScimJSONResponse:
    result = _fetch_user_or_404(user_id, dal)
    if isinstance(result, ScimJSONResponse):
        return result
    user = result
    # A concurrent rename moves the membership row, so the address that this
    # delete removes is read under the lock that the rename holds.
    dal.lock_user(user)

    # If no SCIM mapping exists, the user was already deleted from
    # SCIM's perspective — return 404 per RFC 7644 §3.6.
    mapping = dal.get_user_mapping_by_user_id(user.id)
    if not mapping:
        return scim_error_response(404, f"User {user_id} not found")

    dal.deactivate_user(user)
    dal.delete_user_mapping(mapping.id)
    dal.flush()
    membership.leave(user.email, _oauth_identities(user))
    membership.release_freed_seats(dal.session, user_deactivated=True)

    # The tenant commit first: a second DELETE returns 404, so a membership
    # removed without it could never be put back by a retry.
    dal.commit()
    membership.commit()

    return Response(status_code=204)


def _fetch_group_or_404(group_id: str, dal: ScimDAL) -> UserGroup | ScimJSONResponse:
    """Parse *group_id* as int, look up the group, or return a 404 error."""
    try:
        gid = int(group_id)
    except ValueError:
        return scim_error_response(404, f"Group {group_id} not found")
    group = dal.get_group(gid)
    if not group:
        return scim_error_response(404, f"Group {group_id} not found")
    return group


def _parse_member_uuids(
    members: list[ScimGroupMember],
) -> tuple[list[UUID], str | None]:
    """Parse member value strings to UUIDs.

    Returns (uuid_list, error_message). error_message is None on success.
    """
    uuids: list[UUID] = []
    for m in members:
        try:
            uuids.append(UUID(m.value))
        except ValueError:
            return [], f"Invalid member ID: {m.value}"
    return uuids, None


def _validate_and_parse_members(
    members: list[ScimGroupMember], dal: ScimDAL
) -> tuple[list[UUID], str | None]:
    """Parse and validate member UUIDs exist in the database.

    Returns (uuid_list, error_message). error_message is None on success.
    """
    uuids, err = _parse_member_uuids(members)
    if err:
        return [], err

    if uuids:
        missing = dal.validate_member_ids(uuids)
        if missing:
            return [], f"Member(s) not found: {', '.join(str(u) for u in missing)}"

    return uuids, None


# ---------------------------------------------------------------------------
# Group CRUD (RFC 7644 §3)
# ---------------------------------------------------------------------------


@scim_router.get("/Groups", response_model=None)
def list_groups(
    filter: str | None = Query(None),
    excludedAttributes: str | None = None,
    startIndex: int = Query(1, ge=1),
    count: int = Query(100, ge=0, le=500),
    _token: ScimToken = Depends(verify_scim_token),
    provider: ScimProvider = Depends(_get_provider),
    db_session: Session = Depends(get_session),
) -> ScimListResponse | ScimJSONResponse:
    """List groups with optional SCIM filter and pagination."""
    dal = ScimDAL(db_session)
    dal.update_token_last_used(_token.id)
    dal.commit()

    try:
        scim_filter = parse_scim_filter(filter)
    except ValueError as e:
        return scim_error_response(400, str(e))

    try:
        groups_with_ext_ids, total = dal.list_groups(scim_filter, startIndex, count)
    except ValueError as e:
        return scim_error_response(400, str(e))

    excluded = _parse_excluded_attributes(excludedAttributes)
    members = (
        {}
        if "members" in excluded
        else dal.get_groups_members_batch([g.id for g, _ in groups_with_ext_ids])
    )
    resources: list[ScimUserResource | ScimGroupResource] = [
        provider.build_group_resource(group, members.get(group.id, []), ext_id)
        for group, ext_id in groups_with_ext_ids
    ]

    return _build_list_response(resources, total, startIndex, count, excluded=excluded)


@scim_router.get("/Groups/{group_id}", response_model=None)
def get_group(
    group_id: str,
    excludedAttributes: str | None = None,
    _token: ScimToken = Depends(verify_scim_token),
    provider: ScimProvider = Depends(_get_provider),
    db_session: Session = Depends(get_session),
) -> ScimGroupResource | ScimJSONResponse:
    """Get a single group by ID."""
    dal = ScimDAL(db_session)
    dal.update_token_last_used(_token.id)
    dal.commit()

    result = _fetch_group_or_404(group_id, dal)
    if isinstance(result, ScimJSONResponse):
        return result
    group = result

    # RFC 7644 §3.4.2.5 — IdP may request certain attributes be omitted
    excluded = _parse_excluded_attributes(excludedAttributes)

    mapping = dal.get_group_mapping_by_group_id(group.id)
    members = [] if "members" in excluded else dal.get_group_members(group.id)

    resource = provider.build_group_resource(
        group, members, mapping.external_id if mapping else None
    )

    if excluded:
        return ScimJSONResponse(content=_apply_exclusions(resource, excluded))

    return _scim_resource_response(resource)


@scim_router.post("/Groups", status_code=201, response_model=None)
def create_group(
    group_resource: ScimGroupResource,
    _token: ScimToken = Depends(verify_scim_token),
    provider: ScimProvider = Depends(_get_provider),
    db_session: Session = Depends(get_session),
) -> ScimGroupResource | ScimJSONResponse:
    """Create a new group from a SCIM provisioning request."""
    dal = ScimDAL(db_session)
    dal.update_token_last_used(_token.id)
    # The token row before the membership lock, the order the user handlers
    # take them in through default group assignment.
    db_session.flush()
    lock_group_membership(db_session)

    if group_resource.displayName in _RESERVED_GROUP_NAMES:
        return scim_error_response(
            409, f"'{group_resource.displayName}' is a reserved group name."
        )

    if dal.get_group_by_name(group_resource.displayName):
        return scim_error_response(
            409, f"Group with name '{group_resource.displayName}' already exists"
        )

    member_uuids, err = _validate_and_parse_members(group_resource.members, dal)
    if err:
        return scim_error_response(400, err)

    db_group = UserGroup(
        name=group_resource.displayName,
        is_up_to_date=True,
        time_last_modified_by_user=func.now(),
    )
    try:
        dal.add_group(db_group)
    except IntegrityError:
        dal.rollback()
        return scim_error_response(
            409, f"Group with name '{group_resource.displayName}' already exists"
        )

    dal.add_permission_grant_to_group(
        group_id=db_group.id,
        permission=Permission.BASIC_ACCESS,
        grant_source=GrantSource.SYSTEM,
    )

    dal.upsert_group_members(db_group.id, member_uuids)

    external_id = group_resource.externalId
    if external_id:
        dal.create_group_mapping(external_id=external_id, user_group_id=db_group.id)

    dal.commit()

    emit_audit_event(
        AuditAction.USER_GROUP_CREATE,
        AuditOutcome.SUCCESS,
        actor=_scim_actor(_token),
        resource_type="user_group",
        resource_id=db_group.id,
        extra=_scim_extra(
            _token,
            name=group_resource.displayName,
            user_ids=[str(uid) for uid in member_uuids],
            cc_pair_ids=[],
        ),
    )

    members = dal.get_group_members(db_group.id)
    return _scim_resource_response(
        provider.build_group_resource(db_group, members, external_id),
        status_code=201,
    )


@scim_router.put("/Groups/{group_id}", response_model=None)
def replace_group(
    group_id: str,
    group_resource: ScimGroupResource,
    _token: ScimToken = Depends(verify_scim_token),
    provider: ScimProvider = Depends(_get_provider),
    db_session: Session = Depends(get_session),
) -> ScimGroupResource | ScimJSONResponse:
    """Replace a group entirely (RFC 7644 §3.5.1)."""
    dal = ScimDAL(db_session)
    dal.update_token_last_used(_token.id)
    # The token row before the membership lock, the order the user handlers
    # take them in through default group assignment.
    db_session.flush()
    lock_group_membership(db_session)

    result = _fetch_group_or_404(group_id, dal)
    if isinstance(result, ScimJSONResponse):
        return result
    group = result

    if group.name in _RESERVED_GROUP_NAMES and group_resource.displayName != group.name:
        return scim_error_response(
            409, f"'{group.name}' is a reserved group name and cannot be renamed."
        )

    if (
        group_resource.displayName in _RESERVED_GROUP_NAMES
        and group_resource.displayName != group.name
    ):
        return scim_error_response(
            409, f"'{group_resource.displayName}' is a reserved group name."
        )

    member_uuids, err = _validate_and_parse_members(group_resource.members, dal)
    if err:
        return scim_error_response(400, err)

    old_member_ids = {uid for uid, _ in dal.get_group_members(group.id)}

    previous_name = group.name

    dal.update_group(group, name=group_resource.displayName)
    removed_ids = dal.replace_group_members(group.id, member_uuids)
    dal.sync_group_external_id(group.id, group_resource.externalId)

    dal.commit()

    added_ids = sorted(set(member_uuids) - old_member_ids)
    _emit_scim_group_update(
        _token,
        group_id=group.id,
        group_name=group_resource.displayName,
        previous_name=previous_name,
        added_user_ids=added_ids,
        removed_user_ids=sorted(removed_ids),
    )

    members = dal.get_group_members(group.id)
    return _scim_resource_response(
        provider.build_group_resource(group, members, group_resource.externalId)
    )


@scim_router.patch("/Groups/{group_id}", response_model=None)
def patch_group(
    group_id: str,
    patch_request: ScimPatchRequest,
    _token: ScimToken = Depends(verify_scim_token),
    provider: ScimProvider = Depends(_get_provider),
    db_session: Session = Depends(get_session),
) -> ScimGroupResource | ScimJSONResponse:
    """Partially update a group (RFC 7644 §3.5.2).

    Handles member add/remove operations from Okta and Azure AD.
    """
    dal = ScimDAL(db_session)
    dal.update_token_last_used(_token.id)
    # The token row before the membership lock, the order the user handlers
    # take them in through default group assignment.
    db_session.flush()
    lock_group_membership(db_session)

    result = _fetch_group_or_404(group_id, dal)
    if isinstance(result, ScimJSONResponse):
        return result
    group = result

    mapping = dal.get_group_mapping_by_group_id(group.id)
    external_id = mapping.external_id if mapping else None

    current_members = dal.get_group_members(group.id)
    current = provider.build_group_resource(group, current_members, external_id)

    try:
        patched, added_ids, removed_ids = apply_group_patch(
            patch_request.Operations, current, provider.ignored_patch_paths
        )
    except ScimPatchError as e:
        return scim_error_response(e.status, e.detail)

    new_name = patched.displayName if patched.displayName != group.name else None

    if group.name in _RESERVED_GROUP_NAMES and new_name:
        return scim_error_response(
            409, f"'{group.name}' is a reserved group name and cannot be renamed."
        )

    if new_name and new_name in _RESERVED_GROUP_NAMES:
        return scim_error_response(409, f"'{new_name}' is a reserved group name.")

    previous_name = group.name

    dal.update_group(group, name=new_name)

    applied_added: list[UUID] = []
    applied_removed: list[UUID] = []

    if added_ids:
        add_uuids = [UUID(mid) for mid in added_ids if _is_valid_uuid(mid)]
        if add_uuids:
            missing = dal.validate_member_ids(add_uuids)
            if missing:
                return scim_error_response(
                    400,
                    f"Member(s) not found: {', '.join(str(u) for u in missing)}",
                )
            dal.upsert_group_members(group.id, add_uuids)
            applied_added = add_uuids

    if removed_ids:
        remove_uuids = [UUID(mid) for mid in removed_ids if _is_valid_uuid(mid)]
        dal.remove_group_members(group.id, remove_uuids)
        applied_removed = remove_uuids

    dal.sync_group_external_id(group.id, patched.externalId)
    dal.commit()

    _emit_scim_group_update(
        _token,
        group_id=group.id,
        group_name=patched.displayName,
        previous_name=previous_name,
        added_user_ids=applied_added,
        removed_user_ids=applied_removed,
    )

    members = dal.get_group_members(group.id)
    return _scim_resource_response(
        provider.build_group_resource(group, members, patched.externalId)
    )


@scim_router.delete("/Groups/{group_id}", status_code=204, response_model=None)
def delete_group(
    group_id: str,
    _token: ScimToken = Depends(verify_scim_token),
    db_session: Session = Depends(get_session),
) -> Response | ScimJSONResponse:
    """Delete a group (RFC 7644 §3.6)."""
    dal = ScimDAL(db_session)
    dal.update_token_last_used(_token.id)
    # The token row before the membership lock, the order the user handlers
    # take them in through default group assignment.
    db_session.flush()
    lock_group_membership(db_session)

    result = _fetch_group_or_404(group_id, dal)
    if isinstance(result, ScimJSONResponse):
        return result
    group = result

    if group.name in _RESERVED_GROUP_NAMES:
        return scim_error_response(409, f"'{group.name}' is a reserved group name.")

    mapping = dal.get_group_mapping_by_group_id(group.id)
    if mapping:
        dal.delete_group_mapping(mapping.id)

    deleted_group_id = group.id
    group_name = group.name
    affected_user_ids = dal.delete_group_with_members(group)

    dal.commit()

    emit_audit_event(
        AuditAction.USER_GROUP_DELETE,
        AuditOutcome.SUCCESS,
        actor=_scim_actor(_token),
        resource_type="user_group",
        resource_id=deleted_group_id,
        extra=_scim_extra(
            _token,
            name=group_name,
            member_ids=[str(uid) for uid in affected_user_ids],
            member_count=len(affected_user_ids),
        ),
    )

    return Response(status_code=204)


def _is_valid_uuid(value: str) -> bool:
    """Check if a string is a valid UUID."""
    try:
        UUID(value)
        return True
    except ValueError:
        return False
