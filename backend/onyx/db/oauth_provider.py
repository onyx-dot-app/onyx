from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from typing import Any, cast
from uuid import UUID

from mcp.shared.auth import OAuthClientInformationFull
from sqlalchemy import and_, delete, func, or_, select, tuple_, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from onyx.auth.constants import (
    OAUTH_PROVIDER_ACCESS_LIFETIME,
    OAUTH_PROVIDER_CLIENT_IDLE_LIFETIME,
    OAUTH_PROVIDER_GRANT_LIFETIME,
    OAUTH_PROVIDER_MAX_NEW_DYNAMIC_CLIENTS_PER_USER,
    OAUTH_PROVIDER_MAX_UNGRANTED_CLIENTS_PER_HOUR,
    OAUTH_PROVIDER_MAX_UNGRANTED_CLIENTS_PER_SOURCE_PER_HOUR,
    OAUTH_PROVIDER_UNGRANTED_CLIENT_LIFETIME,
)
from onyx.auth.oauth_provider import (
    OAuthProviderTokenKind,
    generate_oauth_provider_token,
    is_valid_oauth_provider_grant_scope,
    parse_oauth_provider_token,
)
from onyx.auth.pat import hash_pat
from onyx.auth.permissions import has_global_permission
from onyx.db.engine.shard_registry import ShardConfigurationError
from onyx.db.engine.shard_routing import ShardLookupError
from onyx.db.engine.sql_engine import get_catalog_session
from onyx.db.enums import AccountType, Permission
from onyx.db.models import (
    OAuthProviderClient,
    OAuthProviderGrant,
    OAuthProviderToken,
    User,
    UserTenantMapping,
    UserTenantMappingOAuthAccount,
)
from onyx.oauth_provider.models import (
    OAuthProviderGrantInfo,
    OAuthProviderOwner,
    OAuthProviderTokenInfo,
    OAuthProviderTokenPair,
)
from shared_configs.configs import MULTI_TENANT, POSTGRES_DEFAULT_SCHEMA
from shared_configs.contextvars import get_current_tenant_id

OAUTH_PROVIDER_STORAGE_ERRORS = (
    SQLAlchemyError,
    ShardConfigurationError,
    ShardLookupError,
)

# The registration fields that Onyx reads. Registration drops all other fields.
OAUTH_PROVIDER_CLIENT_METADATA_FIELDS = frozenset(
    {
        "client_name",
        "redirect_uris",
        "grant_types",
        "response_types",
        "token_endpoint_auth_method",
        "scope",
    }
)
_STORED_CLIENT_FIELDS = OAUTH_PROVIDER_CLIENT_METADATA_FIELDS | {
    "client_id",
    "client_id_issued_at",
}
_REGISTRATION_LOCK_KEY = "oauth_provider_client_registration"
_GRANT_LOCK_KEY = "oauth_provider_user_grant"


class OAuthProviderRegistrationLimitError(Exception):
    pass


class OAuthProviderClientLimitError(Exception):
    pass


def register_oauth_provider_client(
    client: OAuthClientInformationFull, *, source: str | None
) -> None:
    """``source`` is a hash of the sender's network, or None when the request
    had no public client address. Raises OAuthProviderRegistrationLimitError
    when the source or the deployment has too many clients that await a grant."""
    if (
        not client.client_id
        or len(client.client_id) > 64
        or client.token_endpoint_auth_method != "none"
        or client.client_secret is not None
    ):
        raise ValueError("Only public OAuth provider clients can be registered")
    if client.client_name is not None and len(client.client_name) > 256:
        raise ValueError("OAuth provider client name exceeds 256 characters")
    with get_catalog_session() as session:
        session.execute(
            select(
                func.pg_advisory_xact_lock(
                    func.hashtextextended(_REGISTRATION_LOCK_KEY, 0)
                )
            )
        )
        recent_ungranted = (
            select(func.count())
            .select_from(OAuthProviderClient)
            .where(
                OAuthProviderClient.awaiting_grant,
                OAuthProviderClient.created_at
                > datetime.now(timezone.utc) - timedelta(hours=1),
            )
        )
        if (
            source is not None
            and (
                session.scalar(
                    recent_ungranted.where(
                        OAuthProviderClient.registration_source == source
                    )
                )
                or 0
            )
            >= OAUTH_PROVIDER_MAX_UNGRANTED_CLIENTS_PER_SOURCE_PER_HOUR
        ):
            raise OAuthProviderRegistrationLimitError()
        if (
            session.scalar(recent_ungranted) or 0
        ) >= OAUTH_PROVIDER_MAX_UNGRANTED_CLIENTS_PER_HOUR:
            raise OAuthProviderRegistrationLimitError()
        session.add(
            OAuthProviderClient(
                client_id=client.client_id,
                client_metadata=client.model_dump(
                    mode="json", exclude_none=True, include=set(_STORED_CLIENT_FIELDS)
                ),
                awaiting_grant=True,
                registration_source=source,
            )
        )
        session.commit()


def get_oauth_provider_client(client_id: str) -> OAuthClientInformationFull | None:
    if len(client_id) > 64:
        return None
    with get_catalog_session() as session:
        stored = session.get(OAuthProviderClient, client_id)
        if stored is None:
            return None
        client = OAuthClientInformationFull.model_validate(stored.client_metadata)
        if (
            client.client_id != client_id
            or client.token_endpoint_auth_method != "none"
            or client.client_secret is not None
        ):
            return None
        return client


def mark_oauth_provider_client_granted(client_id: str) -> bool:
    """Clear awaiting_grant before the first grant of a registered client
    commits, so that cleanup cannot delete a client that holds a grant.
    Returns False when the registration no longer exists."""
    with get_catalog_session() as session:
        result = session.execute(
            update(OAuthProviderClient)
            .where(OAuthProviderClient.client_id == client_id)
            .values(awaiting_grant=False, last_used_at=datetime.now(timezone.utc))
        )
        session.commit()
    return (cast(CursorResult[Any], result).rowcount or 0) > 0


def record_oauth_provider_client_use(client_id: str) -> None:
    """Record that a registered client refreshed a grant: clear awaiting_grant
    and move last_used_at, at most once in 5 minutes. Lookups do not count as
    use, because anyone can look up a client through /authorize."""
    now = datetime.now(timezone.utc)
    with get_catalog_session() as session:
        session.execute(
            update(OAuthProviderClient)
            .where(
                OAuthProviderClient.client_id == client_id,
                or_(
                    OAuthProviderClient.awaiting_grant,
                    OAuthProviderClient.last_used_at <= now - timedelta(minutes=5),
                ),
            )
            .values(awaiting_grant=False, last_used_at=now)
        )
        session.commit()


def _recent_dynamic_client_ids(session: Session, user_id: UUID) -> set[str]:
    return set(
        session.scalars(
            select(OAuthProviderGrant.client_id)
            .where(
                OAuthProviderGrant.user_id == user_id,
                OAuthProviderGrant.created_at
                > datetime.now(timezone.utc) - OAUTH_PROVIDER_GRANT_LIFETIME,
                ~OAuthProviderGrant.client_id.startswith("https://"),
            )
            .distinct()
        )
    )


def oauth_provider_user_at_client_limit(
    session: Session, *, user_id: UUID, client_id: str
) -> bool:
    """Whether a grant to ``client_id`` would give ``user_id`` more than the
    allowed number of new registered clients in the grant lifetime. CIMD
    clients (an https:// client_id) have no registration row and do not count.
    A client that the user already approved in that time does not count again."""
    if client_id.startswith("https://"):
        return False
    recent = _recent_dynamic_client_ids(session, user_id)
    return (
        client_id not in recent
        and len(recent) >= OAUTH_PROVIDER_MAX_NEW_DYNAMIC_CLIENTS_PER_USER
    )


def _issue_tokens(
    session: Session, grant: OAuthProviderGrant, *, issue_refresh: bool, now: datetime
) -> OAuthProviderTokenPair:
    access_token = generate_oauth_provider_token(
        get_current_tenant_id(), OAuthProviderTokenKind.ACCESS
    )
    expires_at = min(now + OAUTH_PROVIDER_ACCESS_LIFETIME, grant.expires_at)
    session.add(
        OAuthProviderToken(
            token_hash=hash_pat(access_token),
            grant_id=grant.id,
            kind="access",
            expires_at=expires_at,
        )
    )
    refresh_token: str | None = None
    if issue_refresh:
        refresh_token = generate_oauth_provider_token(
            get_current_tenant_id(), OAuthProviderTokenKind.REFRESH
        )
        session.add(
            OAuthProviderToken(
                token_hash=hash_pat(refresh_token),
                grant_id=grant.id,
                kind="refresh",
                expires_at=grant.expires_at,
            )
        )
    session.flush()
    return OAuthProviderTokenPair(
        grant_id=grant.id,
        access_token=access_token,
        refresh_token=refresh_token,
        expires_at=expires_at,
        scopes=tuple(grant.scopes),
    )


def create_oauth_provider_grant__no_commit(
    session: Session,
    *,
    user_id: UUID,
    client_id: str,
    client_name: str,
    redirect_host: str,
    resource: str,
    scopes: list[str],
    issue_refresh: bool,
) -> OAuthProviderTokenPair | None:
    """`scopes` are the ones the user approved. A consent page opened before
    read:chat was added approved read:search only."""
    user = session.get(User, user_id, populate_existing=True)
    if (
        not is_valid_oauth_provider_grant_scope(scopes)
        or user is None
        or not user.is_active
        or user.account_type != AccountType.STANDARD
        or not has_global_permission(user, Permission.READ_SEARCH)
        or not has_global_permission(user, Permission.CREATE_USER_API_KEYS)
    ):
        return None
    session.execute(
        select(
            func.pg_advisory_xact_lock(
                func.hashtextextended(f"{_GRANT_LOCK_KEY}:{user_id}", 0)
            )
        )
    )
    if oauth_provider_user_at_client_limit(
        session, user_id=user_id, client_id=client_id
    ):
        raise OAuthProviderClientLimitError()
    now = datetime.now(timezone.utc)
    grant = OAuthProviderGrant(
        user_id=user_id,
        client_id=client_id,
        client_name=client_name,
        redirect_host=redirect_host,
        resource=resource,
        scopes=scopes,
        created_at=now,
        expires_at=now
        + (
            OAUTH_PROVIDER_GRANT_LIFETIME
            if issue_refresh
            else OAUTH_PROVIDER_ACCESS_LIFETIME
        ),
    )
    session.add(grant)
    session.flush()
    return _issue_tokens(session, grant, issue_refresh=issue_refresh, now=now)


def _lock_token_grant(
    session: Session, raw_token: str, *, resource: str, client_id: str
) -> tuple[OAuthProviderGrant, OAuthProviderToken] | None:
    parsed = parse_oauth_provider_token(raw_token)
    if parsed is None or parsed.tenant_id != get_current_tenant_id():
        return None
    grant_id = session.scalar(
        select(OAuthProviderToken.grant_id).where(
            OAuthProviderToken.token_hash == parsed.token_hash,
            OAuthProviderToken.kind == parsed.kind.value,
        )
    )
    if grant_id is None:
        return None
    grant = session.scalar(
        select(OAuthProviderGrant)
        .where(
            OAuthProviderGrant.id == grant_id,
            OAuthProviderGrant.client_id == client_id,
            OAuthProviderGrant.resource == resource,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if grant is None:
        return None
    # Reread after acquiring the grant lock: a concurrent rotation may have
    # consumed the token while this transaction waited for that lock.
    token = session.get(OAuthProviderToken, parsed.token_hash, populate_existing=True)
    if token is None:
        return None
    return grant, token


def load_oauth_provider_refresh__no_commit(
    session: Session, raw_token: str, *, client_id: str, resource: str
) -> OAuthProviderTokenInfo | None:
    locked = _lock_token_grant(
        session, raw_token, client_id=client_id, resource=resource
    )
    if locked is None:
        return None
    grant, token = locked
    now = datetime.now(timezone.utc)
    if (
        token.kind != "refresh"
        or grant.revoked_at is not None
        or grant.expires_at <= now
        or token.expires_at <= now
    ):
        return None
    if token.consumed_at is not None:
        grant.revoked_at = now
        session.flush()
        return None
    user = session.get(User, grant.user_id, populate_existing=True)
    if user is None or not user.is_active or user.account_type != AccountType.STANDARD:
        return None
    return OAuthProviderTokenInfo(
        grant=OAuthProviderGrantInfo.model_validate(grant),
        kind=OAuthProviderTokenKind.REFRESH,
        expires_at=token.expires_at,
    )


def rotate_oauth_provider_refresh__no_commit(
    session: Session, raw_token: str, *, client_id: str, resource: str
) -> OAuthProviderTokenPair | None:
    info = load_oauth_provider_refresh__no_commit(
        session, raw_token, client_id=client_id, resource=resource
    )
    if info is None:
        return None
    token = session.get(OAuthProviderToken, hash_pat(raw_token))
    grant = session.get(OAuthProviderGrant, info.grant.id)
    if token is None or grant is None:
        return None
    now = datetime.now(timezone.utc)
    token.consumed_at = now
    session.execute(
        delete(OAuthProviderToken).where(
            OAuthProviderToken.grant_id == grant.id,
            OAuthProviderToken.kind == "access",
            OAuthProviderToken.expires_at <= now,
        )
    )
    return _issue_tokens(session, grant, issue_refresh=True, now=now)


async def resolve_oauth_provider_access_token(
    session: AsyncSession, raw_token: str, *, resource: str
) -> tuple[User, OAuthProviderTokenInfo] | None:
    parsed = parse_oauth_provider_token(raw_token)
    if (
        parsed is None
        or parsed.kind != OAuthProviderTokenKind.ACCESS
        or parsed.tenant_id != get_current_tenant_id()
    ):
        return None
    now = datetime.now(timezone.utc)
    row = (
        (
            await session.execute(
                select(User, OAuthProviderGrant, OAuthProviderToken)
                .join(OAuthProviderGrant, OAuthProviderGrant.user_id == User.id)
                .join(
                    OAuthProviderToken,
                    OAuthProviderToken.grant_id == OAuthProviderGrant.id,
                )
                .where(
                    OAuthProviderToken.token_hash == parsed.token_hash,
                    OAuthProviderToken.kind == "access",
                    OAuthProviderToken.expires_at > now,
                    OAuthProviderGrant.expires_at > now,
                    OAuthProviderGrant.revoked_at.is_(None),
                    OAuthProviderGrant.resource == resource,
                    User.__table__.c.is_active.is_(True),
                    User.account_type == AccountType.STANDARD,
                )
            )
        )
        .unique()
        .one_or_none()
    )
    if row is None:
        return None
    user, grant, token = row
    return user, OAuthProviderTokenInfo(
        grant=OAuthProviderGrantInfo.model_validate(grant),
        kind=OAuthProviderTokenKind.ACCESS,
        expires_at=token.expires_at,
    )


def revoke_oauth_provider_token__no_commit(
    session: Session, raw_token: str, *, client_id: str, resource: str
) -> OAuthProviderGrant | None:
    """Revoke the token's grant. Returns the grant when this call revoked it."""
    locked = _lock_token_grant(
        session, raw_token, client_id=client_id, resource=resource
    )
    if locked is None:
        return None
    grant, _ = locked
    if grant.revoked_at is not None:
        return None
    grant.revoked_at = datetime.now(timezone.utc)
    return grant


def list_oauth_provider_grants(
    session: Session, user_id: UUID
) -> list[OAuthProviderGrantInfo]:
    grants = session.scalars(
        select(OAuthProviderGrant)
        .where(
            OAuthProviderGrant.user_id == user_id,
            OAuthProviderGrant.revoked_at.is_(None),
            OAuthProviderGrant.expires_at > datetime.now(timezone.utc),
        )
        .order_by(OAuthProviderGrant.created_at.desc())
    )
    return [OAuthProviderGrantInfo.model_validate(grant) for grant in grants]


def revoke_oauth_provider_grant__no_commit(
    session: Session, *, grant_id: UUID, user_id: UUID
) -> bool:
    grant = session.scalar(
        select(OAuthProviderGrant)
        .where(OAuthProviderGrant.id == grant_id, OAuthProviderGrant.user_id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if grant is None:
        return False
    if grant.revoked_at is None:
        grant.revoked_at = datetime.now(timezone.utc)
    return True


def oauth_provider_tenant_has_members(tenant_id: str) -> bool:
    """Whether ``tenant_id`` names a workspace with at least one active member.

    Used to reject OAuth tokens whose embedded tenant does not exist before any
    tenant schema is queried."""
    if not MULTI_TENANT:
        return tenant_id == POSTGRES_DEFAULT_SCHEMA
    if tenant_id == POSTGRES_DEFAULT_SCHEMA:
        return False
    with get_catalog_session() as session:
        return (
            session.scalar(
                select(UserTenantMapping.tenant_id)
                .where(
                    UserTenantMapping.tenant_id == tenant_id,
                    UserTenantMapping.active.is_(True),
                )
                .limit(1)
            )
            is not None
        )


def oauth_provider_owner_is_member(
    tenant_id: str, email: str, identities: Sequence[tuple[str, str]]
) -> bool:
    """Whether a grant owner still belongs to ``tenant_id``.

    The owner counts as a member through an active catalog mapping for their
    email or for one of their linked OAuth identities."""
    if not MULTI_TENANT:
        return tenant_id == POSTGRES_DEFAULT_SCHEMA
    subject_membership = (
        select(UserTenantMappingOAuthAccount.oauth_name)
        .where(
            UserTenantMappingOAuthAccount.tenant_id == UserTenantMapping.tenant_id,
            UserTenantMappingOAuthAccount.email == UserTenantMapping.email,
            tuple_(
                UserTenantMappingOAuthAccount.oauth_name,
                UserTenantMappingOAuthAccount.account_id,
            ).in_(identities),
        )
        .exists()
    )
    with get_catalog_session() as session:
        return (
            session.scalar(
                select(UserTenantMapping.tenant_id)
                .where(
                    UserTenantMapping.tenant_id == tenant_id,
                    UserTenantMapping.active.is_(True),
                    or_(UserTenantMapping.email == email.lower(), subject_membership),
                )
                .limit(1)
            )
            is not None
        )


def oauth_provider_owner_snapshot(user: User) -> OAuthProviderOwner:
    """Copy the fields the membership check needs, so it can run after the
    tenant session that loaded ``user`` has closed."""
    return OAuthProviderOwner(
        user_id=user.id,
        email=user.email,
        oauth_identities=tuple(
            (account.oauth_name, account.account_id) for account in user.oauth_accounts
        ),
    )


def get_oauth_provider_owner(
    session: Session, user_id: UUID
) -> OAuthProviderOwner | None:
    """Snapshot of the active user ``user_id``, or None if they are gone or inactive."""
    user = session.get(User, user_id, populate_existing=True)
    if user is None or not user.is_active:
        return None
    return oauth_provider_owner_snapshot(user)


def get_oauth_provider_token_owner(
    session: Session,
    raw_token: str,
    *,
    client_id: str,
    resource: str,
) -> OAuthProviderOwner | None:
    """Snapshot of the active user who owns ``raw_token`` for this client and
    resource, in the current tenant. Accepts access and refresh tokens."""
    parsed = parse_oauth_provider_token(raw_token)
    if parsed is None or parsed.tenant_id != get_current_tenant_id():
        return None
    user = (
        session.scalars(
            select(User)
            .join(OAuthProviderGrant, OAuthProviderGrant.user_id == User.id)
            .join(
                OAuthProviderToken, OAuthProviderToken.grant_id == OAuthProviderGrant.id
            )
            .where(
                OAuthProviderToken.token_hash == parsed.token_hash,
                OAuthProviderToken.kind == parsed.kind.value,
                OAuthProviderGrant.client_id == client_id,
                OAuthProviderGrant.resource == resource,
                User.__table__.c.is_active.is_(True),
            )
        )
        .unique()
        .one_or_none()
    )
    if user is None:
        return None
    return oauth_provider_owner_snapshot(user)


def delete_expired_oauth_provider_grants__no_commit(
    session: Session, *, now: datetime
) -> int:
    # Keep each grant for the full grant lifetime, so the per-user client
    # limit also counts short grants (clients without refresh tokens).
    result = session.execute(
        delete(OAuthProviderGrant).where(
            OAuthProviderGrant.expires_at <= now,
            OAuthProviderGrant.created_at <= now - OAUTH_PROVIDER_GRANT_LIFETIME,
        )
    )
    return cast(CursorResult[Any], result).rowcount or 0


def delete_idle_oauth_provider_clients__no_commit(
    session: Session, *, now: datetime
) -> int:
    result = session.execute(
        delete(OAuthProviderClient).where(
            or_(
                OAuthProviderClient.last_used_at
                <= now - OAUTH_PROVIDER_CLIENT_IDLE_LIFETIME,
                and_(
                    OAuthProviderClient.awaiting_grant,
                    OAuthProviderClient.created_at
                    <= now - OAUTH_PROVIDER_UNGRANTED_CLIENT_LIFETIME,
                ),
            )
        )
    )
    return cast(CursorResult[Any], result).rowcount or 0
