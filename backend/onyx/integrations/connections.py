import asyncio
import re
import time
from collections.abc import Collection, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

import httpx
import httpx2
from pydantic import JsonValue, ValidationError
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as DatabaseTimeoutError
from sqlalchemy.orm import Session

from onyx.auth.oauth_refresher import (
    login_refresh_refused,
    onyx_login_refresh_lock_name,
    refresh_oauth_account_sync,
)
from onyx.auth.oauth_token_manager import (
    MAX_TOKEN_RESPONSE_BYTES,
    validate_oauth_endpoint_url,
)
from onyx.cache.interface import CacheLockAcquisitionError
from onyx.cache.locks import cache_shared_lock
from onyx.db.engine.sql_engine import (
    get_session_with_current_tenant,
    prepare_unpooled_session,
)
from onyx.db.enums import (
    ApiAppType,
    IntegrationAuthMethod,
    IntegrationAuthMode,
    IntegrationConnectionStatus,
    IntegrationKind,
    IntegrationLegacyFormat,
    IntegrationOAuthProviderMode,
)
from onyx.db.integration import (
    get_api_app_for_integration,
    list_mcp_servers,
    list_mcp_servers_by_integration,
    lock_integration__no_commit,
)
from onyx.db.integration_connection import (
    get_connection_by_id,
    get_connection_with_organization,
    get_oauth_client,
    get_oauth_clients,
    list_connections,
    mark_connection_needs_reconnect__no_commit,
    mark_integration_connections_needs_reconnect__no_commit,
    reload_connection,
    update_connection_secret__no_commit,
    upsert_connection__no_commit,
)
from onyx.db.models import (
    Integration,
    IntegrationConnection,
    IntegrationOAuthClient,
    OAuthAccount,
    User,
)
from onyx.db.users import fetch_user_by_id, reload_oauth_account
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.connection_models import (
    ONYX_LOGIN_UNAVAILABLE_REASON,
    SIGN_IN_EXPIRED_REASON,
    SIGN_IN_NOT_RENEWED_REASON,
    SIGN_IN_SETTINGS_CHANGED_REASON,
    ConnectionProblem,
    ConnectionRecord,
    ConnectionSecret,
    ConnectionState,
    IntegrationStatus,
    RefreshedGrant,
    ResolvedConnection,
    SignInSettings,
    connection_refresh_lock_name,
    expiry_from_expires_in,
    legacy_organization_defaults,
    merge_legacy_defaults,
    read_connection,
    read_oauth_client,
    secret_fingerprint,
)
from onyx.integrations.integration_catalog import (
    catalog_entry_of,
    catalog_product_of,
    load_mcp_server_config,
    uses_onyx_client,
)
from onyx.integrations.models import CatalogIntegration, McpServerConfig
from onyx.integrations.unsaved_grant import (
    UnsavedGrant,
    keep_unsaved_grant,
    read_unsaved_grant,
)
from onyx.oauth.authorization_attempt import canonical_json_fingerprint
from onyx.oauth.protocol import authenticate_token_request
from onyx.server.features.integrations.models import CredentialField
from onyx.server.features.mcp.models import (
    DENYLISTED_MCP_HEADERS,
    merge_mcp_headers,
)
from onyx.server.features.mcp.oauth import (
    IntegrationTokenStorage,
    integration_mcp_server_connection,
    make_integration_oauth_provider,
    oauth_error_from_response,
    oauth_token_from_response,
    oauth_token_from_secret,
)
from onyx.server.features.mcp.oauth_discovery import discover_servers_scopes
from onyx.server.features.mcp.ssrf import (
    ResponseBudget,
    mcp_ssrf_httpx_client_factory,
)
from onyx.server.security.models import outbound_ssrf_params
from onyx.server.security.store import get_security_settings
from onyx.tools.tool_implementations.api_app.openapi_parsing import (
    openapi_to_url,
    parse_openapi_document,
)
from onyx.utils.encryption import reject_masked_credentials
from onyx.utils.logger import setup_logger
from onyx.utils.threadpool_concurrency import run_async_sync_no_cancel
from onyx.utils.url_httpx2 import SSRFGuardAsyncClient

logger = setup_logger()

# Refresh this long before expiry so no request leaves with an expired token.
REFRESH_SKEW = timedelta(seconds=120)
_TOKEN_REQUEST_TIMEOUT_S = 30.0
# The waits before each try to save a new token. A database at its connection
# limit can take a connection again some seconds later.
_SAVE_WAITS_S = (0.0, 1.0, 3.0, 6.0)
_REFRESH_LOCK_WAIT_S = _TOKEN_REQUEST_TIMEOUT_S + 5.0
# The lease must outlast the token request, the waits of the save, and its last
# try, which can wait 30 s for the pool. Else a second process sends the refresh
# token that the service already ended.
REFRESH_LOCK_LEASE_S = _TOKEN_REQUEST_TIMEOUT_S + sum(_SAVE_WAITS_S) + 50.0
_LOGIN_REFRESH_WINDOW_S = 300

# "{{" and "}}" are literal braces; "{name}" is a placeholder.
_TEMPLATE_TOKEN_RE = re.compile(r"\{\{|\}\}|\{([^{}]+)\}")
_PERMANENT_REFRESH_STATUSES = frozenset({400, 401})
_CLIENT_CREDENTIALS_PERMANENT_ERRORS = frozenset(
    {"invalid_client", "unauthorized_client", "invalid_scope", "invalid_grant"}
)
CLIENT_CREDENTIALS_REJECTED_REASON = (
    "The token endpoint refused the client ID, client secret or scopes. "
    "Fix the sign-in settings"
)


SIGN_IN_NOT_RENEWED = ConnectionProblem(
    code=ConnectionState.NEEDS_RECONNECT,
    reason=SIGN_IN_NOT_RENEWED_REASON,
    retry_later=True,
)
_ONYX_LOGIN_LOST = ConnectionProblem(
    code=ConnectionState.NEEDS_RECONNECT, reason=ONYX_LOGIN_UNAVAILABLE_REASON
)


class MissingHeaderValueError(OnyxError):
    def __init__(self, placeholders: list[str]) -> None:
        super().__init__(
            OnyxErrorCode.CREDENTIAL_INVALID,
            "The connection has no value for: " + ", ".join(placeholders),
        )
        self.placeholders = placeholders


class _RefreshPermanentError(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _RefreshTemporaryError(Exception):
    pass


def not_set_up_reason(integration: Integration) -> str:
    return f"{integration.name} is not set up for your organization. Ask your admin."


def _not_connected_reason(integration: Integration) -> str:
    return f"Connect your {integration.name} account to use it."


def _needs_reconnect_reason(integration: Integration, record: ConnectionRecord) -> str:
    return record.status_reason or (
        f"Reconnect your {integration.name} account to use it."
    )


def _signed_in(user: User | None) -> User | None:
    return None if user is None or user.is_anonymous else user


def _connection_or_problem(
    integration: Integration,
    connection: IntegrationConnection | None,
    missing: ConnectionProblem,
    db_session: Session,
    refresh: bool,
) -> ResolvedConnection | ConnectionProblem:
    if connection is None:
        return missing
    record = read_connection(connection)
    if refresh and _needs_refresh(record, datetime.now(timezone.utc)):
        connection = ensure_fresh_connection(connection, integration, db_session)
        if connection is None:
            return missing
        record = read_connection(connection)
    if record.status is IntegrationConnectionStatus.NEEDS_RECONNECT:
        return ConnectionProblem(
            code=ConnectionState.NEEDS_RECONNECT,
            reason=_needs_reconnect_reason(integration, record),
        )
    # After a refresh attempt, a token that is still expired is not usable.
    if record.expires_at is not None and record.expires_at <= datetime.now(
        timezone.utc
    ):
        if not _can_renew(integration, record.secret):
            return ConnectionProblem(
                code=ConnectionState.NEEDS_RECONNECT, reason=SIGN_IN_EXPIRED_REASON
            )
        if refresh:
            return SIGN_IN_NOT_RENEWED
    return ResolvedConnection(
        integration_id=integration.id,
        connection_id=connection.id,
        secret=record.secret,
        secret_fingerprint=secret_fingerprint(record.secret),
        expires_at=record.expires_at,
    )


def resolve_connection(
    integration: Integration,
    acting_user: User | None,
    db_session: Session,
    *,
    refresh: bool = True,
    connections: Mapping[tuple[int, UUID | None], IntegrationConnection] | None = None,
) -> ResolvedConnection | ConnectionProblem:
    """The credential for one call by ``acting_user``, or why there is none.
    The caller always gives the acting user: the chat user, the sandbox
    owner, the owner of a scheduled task, or the user a bot resolves. With
    ``refresh=False`` it only reads and never calls the service."""
    user = _signed_in(acting_user)
    legacy = _may_have_legacy_defaults(integration)
    if integration.auth_mode is IntegrationAuthMode.NONE and not legacy:
        return ResolvedConnection(
            integration_id=integration.id, connection_id=None, secret=None
        )
    if connections is None:
        organization, user_row = get_connection_with_organization(
            db_session, integration.id, user.id if user is not None else None
        )
    else:
        organization = connections.get((integration.id, None))
        user_row = (
            connections.get((integration.id, user.id)) if user is not None else None
        )
    resolved = _resolve_by_mode(
        integration, user, organization, user_row, db_session, refresh
    )
    if not legacy:
        return resolved
    return _with_legacy_defaults(integration, user, resolved, organization, user_row)


def _may_have_legacy_defaults(integration: Integration) -> bool:
    """An MCP server, or a custom app with a per-user API key, that the
    migration copied with an old organization row."""
    if integration.auth_mode is IntegrationAuthMode.SHARED:
        return False
    if integration.kind is IntegrationKind.MCP:
        return True
    return (
        integration.auth_mode is IntegrationAuthMode.INDIVIDUAL
        and integration.auth_method is IntegrationAuthMethod.API_KEY
    )


def _fills_template(
    integration: Integration, secret: ConnectionSecret, user: User | None
) -> bool:
    try:
        render_headers(
            integration.header_template,
            secret,
            extra_values={"user_email": user.email} if user is not None else None,
        )
    except MissingHeaderValueError:
        return False
    return True


def _with_legacy_defaults(
    integration: Integration,
    signed_in_user: User | None,
    resolved: ResolvedConnection | ConnectionProblem,
    organization: IntegrationConnection | None,
    user_row: IntegrationConnection | None,
) -> ResolvedConnection | ConnectionProblem:
    """Add what an old organization row gave every user: the template of
    an MCP admin config, or the field values of a custom app. A custom app
    user with no row calls with the organization values when they fill the
    template, and an MCP server with no sign-in needs the values a user
    saved for its template."""
    if (
        isinstance(resolved, ConnectionProblem)
        and resolved.code is not ConnectionState.NOT_CONNECTED
    ):
        return resolved
    defaults = (
        legacy_organization_defaults(
            organization,
            template_in_headers=integration.auth_method
            is IntegrationAuthMethod.API_KEY,
        )
        if organization is not None
        else None
    )
    if organization is None or defaults is None:
        return resolved
    if isinstance(resolved, ConnectionProblem):
        if (
            signed_in_user is not None
            and organization.legacy_format
            == IntegrationLegacyFormat.EXTERNAL_APP_ORG.value
            and integration.header_template
            and _fills_template(integration, defaults, signed_in_user)
        ):
            organization_record = read_connection(organization)
            if (
                organization_record.status
                is IntegrationConnectionStatus.NEEDS_RECONNECT
            ):
                return ConnectionProblem(
                    code=ConnectionState.NEEDS_RECONNECT,
                    reason=_needs_reconnect_reason(integration, organization_record),
                )
            return ResolvedConnection(
                integration_id=integration.id,
                connection_id=organization.id,
                secret=defaults,
                secret_fingerprint=secret_fingerprint(organization_record.secret),
            )
        return resolved
    secret = resolved.secret
    if resolved.connection_id is None:
        saved_record = read_connection(user_row) if user_row else None
        if (
            saved_record is not None
            and saved_record.status is IntegrationConnectionStatus.NEEDS_RECONNECT
        ):
            return ConnectionProblem(
                code=ConnectionState.NEEDS_RECONNECT,
                reason=_needs_reconnect_reason(integration, saved_record),
            )
        saved = saved_record.secret if saved_record else ConnectionSecret()
        saved = (
            saved.model_copy(
                update={
                    "access_token": secret.access_token,
                    "token_type": secret.token_type,
                }
            )
            if secret is not None
            else saved
        )
        merged = merge_legacy_defaults(saved, defaults)
        if not _fills_template(integration, merged, signed_in_user):
            return ConnectionProblem(
                code=ConnectionState.NOT_CONNECTED,
                reason=_not_connected_reason(integration),
            )
        return resolved.model_copy(update={"secret": merged})
    if secret is None:
        return resolved
    return resolved.model_copy(
        update={"secret": merge_legacy_defaults(secret, defaults)}
    )


def _resolve_by_mode(
    integration: Integration,
    user: User | None,
    organization: IntegrationConnection | None,
    user_row: IntegrationConnection | None,
    db_session: Session,
    refresh: bool,
) -> ResolvedConnection | ConnectionProblem:
    if integration.auth_mode is IntegrationAuthMode.NONE:
        return ResolvedConnection(
            integration_id=integration.id, connection_id=None, secret=None
        )

    if integration.auth_mode is IntegrationAuthMode.SHARED:
        if (
            integration.auth_method is IntegrationAuthMethod.CLIENT_CREDENTIALS
            and organization is None
            and refresh
        ):
            problem = _connect_client_credentials_under_lock(integration)
            if problem is not None:
                return problem
            organization, _ = get_connection_with_organization(
                db_session, integration.id, None
            )
        return _connection_or_problem(
            integration,
            organization,
            ConnectionProblem(
                code=ConnectionState.NOT_SET_UP,
                reason=not_set_up_reason(integration),
            ),
            db_session,
            refresh,
        )

    not_connected = ConnectionProblem(
        code=ConnectionState.NOT_CONNECTED,
        reason=_not_connected_reason(integration),
    )
    if user is None:
        return not_connected

    if integration.auth_method is IntegrationAuthMethod.ONYX_LOGIN:
        return _resolve_onyx_login(integration, user, db_session, refresh)

    return _connection_or_problem(
        integration,
        user_row,
        not_connected,
        db_session,
        refresh,
    )


def _live_login_account(user: User) -> OAuthAccount | None:
    if not user.oauth_accounts:
        return None
    return max(user.oauth_accounts, key=lambda link: link.expires_at or 0)


def _login_token_stale(account: OAuthAccount, now: float) -> bool:
    return (
        account.expires_at is not None
        and account.expires_at - now < _LOGIN_REFRESH_WINDOW_S
    )


def _login_token_expired(account: OAuthAccount) -> bool:
    return (
        account.expires_at is not None
        and account.expires_at <= datetime.now(timezone.utc).timestamp()
    )


def _refresh_login_account(user_id: UUID, account_id: UUID) -> bool:
    """Writes in its own session, so the session of the caller stays
    unchanged. True when this call renewed the token."""
    with get_session_with_current_tenant() as db_session:
        account = reload_oauth_account(db_session, account_id)
        db_user = fetch_user_by_id(db_session, user_id)
        if (
            account is None
            or db_user is None
            or not _login_token_stale(account, datetime.now(timezone.utc).timestamp())
            or not refresh_oauth_account_sync(db_user, account, db_session)
        ):
            return False
        db_session.commit()
        return True


def _fresh_onyx_login_account(
    user: User, account: OAuthAccount, db_session: Session
) -> OAuthAccount | ConnectionProblem:
    """Refreshes a token near expiry with no web request and returns the
    account with the current token and expiry. A problem when the token expired
    and was not renewed, or the account was deleted."""
    if not _login_token_stale(account, datetime.now(timezone.utc).timestamp()):
        return account
    refreshed = False
    if account.refresh_token:
        try:
            with cache_shared_lock(
                onyx_login_refresh_lock_name(user.id),
                max_time_lock_held_s=REFRESH_LOCK_LEASE_S,
                wait_for_lock_s=_REFRESH_LOCK_WAIT_S,
                logger=logger,
            ):
                refreshed = _refresh_login_account(user.id, account.id)
        except CacheLockAcquisitionError:
            pass
    # The user can come from the auth session of the request, so read the
    # row in the session of the caller.
    current = reload_oauth_account(db_session, account.id)
    if current is None:
        return _ONYX_LOGIN_LOST
    # A refresh with no expires_in keeps the old expiry.
    if not refreshed and _login_token_expired(current):
        return (
            SIGN_IN_NOT_RENEWED
            if current.refresh_token
            and not login_refresh_refused(current.refresh_token)
            else _ONYX_LOGIN_LOST
        )
    return current


def _resolve_onyx_login(
    integration: Integration, user: User, db_session: Session, refresh: bool
) -> ResolvedConnection | ConnectionProblem:
    account = _live_login_account(user)
    if account is None:
        return ConnectionProblem(
            code=ConnectionState.NOT_CONNECTED, reason=ONYX_LOGIN_UNAVAILABLE_REASON
        )
    current: OAuthAccount | ConnectionProblem = account
    if refresh:
        current = _fresh_onyx_login_account(user, account, db_session)
    elif _login_token_expired(account) and (
        not account.refresh_token or login_refresh_refused(account.refresh_token)
    ):
        current = _ONYX_LOGIN_LOST
    if isinstance(current, ConnectionProblem):
        return current
    return ResolvedConnection(
        integration_id=integration.id,
        connection_id=None,
        secret=ConnectionSecret(access_token=current.access_token, token_type="Bearer"),
        expires_at=(
            datetime.fromtimestamp(current.expires_at, timezone.utc)
            if current.expires_at is not None
            else None
        ),
    )


def _placeholder_values(
    secret: ConnectionSecret, extra_values: Mapping[str, str] | None
) -> dict[str, str]:
    token_values = {
        "access_token": secret.access_token,
        "refresh_token": secret.refresh_token,
        "token_type": secret.token_type,
    }
    return {
        **(extra_values or {}),
        **secret.fields,
        **{key: value for key, value in token_values.items() if value},
    }


def has_placeholder(template: str) -> bool:
    return any(
        match.group(1) is not None for match in _TEMPLATE_TOKEN_RE.finditer(template)
    )


def render_headers(
    header_template: Mapping[str, str] | None,
    secret: ConnectionSecret | None,
    *,
    extra_values: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """``{{``/``}}`` are literal; a missing placeholder raises
    ``MissingHeaderValueError``."""
    secret = secret or ConnectionSecret()
    templates = {
        name: template
        for name, template in merge_mcp_headers(
            secret.headers, dict(header_template or {})
        ).items()
        if name.lower() not in DENYLISTED_MCP_HEADERS
    }
    values = _placeholder_values(secret, extra_values)
    missing = sorted(
        {
            match.group(1)
            for template in templates.values()
            for match in _TEMPLATE_TOKEN_RE.finditer(template)
            if match.group(1) is not None and not values.get(match.group(1))
        }
    )
    if missing:
        raise MissingHeaderValueError(missing)

    def fill(match: re.Match[str]) -> str:
        name = match.group(1)
        return match.group(0)[0] if name is None else values[name]

    return {
        name: _TEMPLATE_TOKEN_RE.sub(fill, template)
        for name, template in templates.items()
    }


def literal_headers(header_template: Mapping[str, str] | None) -> dict[str, str]:
    """The headers of the template that need no connection value."""
    return render_headers(
        {
            name: template
            for name, template in (header_template or {}).items()
            if not has_placeholder(template)
        },
        None,
    )


def _needs_refresh(record: ConnectionRecord, now: datetime) -> bool:
    return (
        record.status is IntegrationConnectionStatus.CONNECTED
        and record.expires_at is not None
        and record.expires_at - now <= REFRESH_SKEW
    )


def ensure_fresh_connection(
    connection: IntegrationConnection,
    integration: Integration,
    db_session: Session,
) -> IntegrationConnection | None:
    """One lock per connection; a permanent error sets Needs reconnect and
    keeps the row. None when another caller deleted the row."""
    if not _needs_refresh(read_connection(connection), datetime.now(timezone.utc)):
        return connection
    renew_connection(connection.id, connection.user_id, integration)
    # Another caller can refresh or delete the row while this one waits.
    return connection if reload_connection(db_session, connection) else None


def refresh_after_rejected_token(
    connection: IntegrationConnection,
    integration: Integration,
) -> None:
    """A source refused the connection's access token before its expiry.
    One refresh under the connection's lock, as ``ensure_fresh_connection``
    takes it: a refused refresh (e.g. invalid_grant after the user revoked
    the grant) sets Needs reconnect, and so does a refused token with no
    refresh token. A new token serves the next call. A short refresh error
    changes nothing."""
    renew_connection(connection.id, connection.user_id, integration, rejected=True)


def renew_connection(
    connection_id: int,
    user_id: UUID | None,
    integration: Integration,
    *,
    rejected: bool = False,
) -> None:
    """One refresh under the connection's lock, in sessions of its own, so
    the caller needs none. When the lock is taken, another caller is
    refreshing the connection now: nothing to do. ``user_id``: the user of
    the connection, None for the organization connection."""
    try:
        with cache_shared_lock(
            connection_refresh_lock_name(integration.id, user_id),
            max_time_lock_held_s=REFRESH_LOCK_LEASE_S,
            wait_for_lock_s=_REFRESH_LOCK_WAIT_S,
            logger=logger,
        ):
            _refresh_under_lock(connection_id, integration, rejected=rejected)
    except CacheLockAcquisitionError:
        logger.info(
            "integration_connection.refresh.lock_contended connection_id=%s",
            connection_id,
        )


def _lock_if_unchanged(
    connection_id: int, secret: ConnectionSecret, db_session: Session
) -> IntegrationConnection | None:
    """The locked row, when it is still connected with ``secret``. An OAuth
    callback or a sign-in settings change does not take the refresh lock, so
    it can change the row while a refresh runs."""
    current = get_connection_by_id(db_session, connection_id, for_update=True)
    if current is not None:
        record = read_connection(current)
        if record.status is IntegrationConnectionStatus.CONNECTED and (
            record.secret.access_token,
            record.secret.refresh_token,
        ) == (secret.access_token, secret.refresh_token):
            return current
    logger.info(
        "integration_connection.refresh.superseded connection_id=%s", connection_id
    )
    return None


def _load_for_refresh(
    connection_id: int, *, rejected: bool
) -> tuple[IntegrationConnection, ConnectionRecord] | None:
    """The row, when it needs a refresh now."""
    with get_session_with_current_tenant() as db_session:
        connection = get_connection_by_id(db_session, connection_id)
        if connection is None:
            return None
        record = read_connection(connection)
    if _needs_refresh(record, datetime.now(timezone.utc)) or (
        rejected and record.status is IntegrationConnectionStatus.CONNECTED
    ):
        return connection, record
    return None


def _refresh_under_lock(
    connection_id: int, integration: Integration, *, rejected: bool = False
) -> None:
    """Works in sessions of its own, so the session of the caller stays
    unchanged. ``rejected``: a source refused the token, so refresh a
    connected row also before its expiry."""
    loaded = _load_for_refresh(connection_id, rejected=rejected)
    # An earlier renewal got this grant, and could not save it.
    unsaved = loaded and read_unsaved_grant(connection_id, loaded[1].secret)
    if loaded and unsaved:
        with get_session_with_current_tenant() as db_session:
            _save_grant(connection_id, loaded[1], unsaved, db_session)
        # The row has another token now. It can have expired in the meantime.
        rejected = False
        loaded = _load_for_refresh(connection_id, rejected=rejected)
    if loaded:
        _refresh_connection(*loaded, integration, rejected=rejected)


def _needs_reconnect_if_unchanged(
    connection_id: int, secret: ConnectionSecret, reason: str
) -> None:
    with get_session_with_current_tenant() as db_session:
        current = _lock_if_unchanged(connection_id, secret, db_session)
        if current is not None:
            mark_connection_needs_reconnect__no_commit(db_session, current, reason)
            db_session.commit()


def _refresh_connection(
    connection: IntegrationConnection,
    record: ConnectionRecord,
    integration: Integration,
    *,
    rejected: bool = False,
) -> None:
    """Holds no session during the token request, which can take long."""
    secret = record.secret
    if not _can_renew(integration, secret):
        expired = record.expires_at is not None and record.expires_at <= datetime.now(
            timezone.utc
        )
        if rejected or expired:
            _needs_reconnect_if_unchanged(connection.id, secret, SIGN_IN_EXPIRED_REASON)
        return

    # Before the request, so that only the connect and the save are left when the
    # service has ended the old refresh token.
    open_save_session = prepare_unpooled_session()
    try:
        grant = _request_refreshed_grant(integration, connection, record)
    except _RefreshTemporaryError as error:
        logger.warning(
            "integration_connection.refresh.temporary connection_id=%s error=%s",
            connection.id,
            error,
        )
        return
    except _RefreshPermanentError as error:
        logger.warning(
            "integration_connection.refresh.permanent connection_id=%s",
            connection.id,
        )
        _needs_reconnect_if_unchanged(connection.id, secret, error.reason)
        return

    renewed = UnsavedGrant(
        secret=grant.secret,
        expires_at=expiry_from_expires_in(grant.expires_in, datetime.now(timezone.utc)),
    )
    # The service can have ended the old refresh token, so only this process has
    # one that works. When no try saves it, or the process ends, the next renewal
    # finds the grant in the cache.
    keep_unsaved_grant(connection.id, secret, renewed)
    # The save does not wait for the pool. The pool is the last try, for a
    # database that takes no new connection.
    tries = [(wait_s, open_save_session) for wait_s in _SAVE_WAITS_S]
    for wait_s, open_session in [*tries, (0.0, get_session_with_current_tenant)]:
        time.sleep(wait_s)
        try:
            with open_session() as db_session:
                _save_grant(connection.id, record, renewed, db_session)
            return
        except (OperationalError, DatabaseTimeoutError) as error:
            # Only the type: the text of the error can hold the values of the row.
            logger.warning(
                "integration_connection.refresh.save_failed connection_id=%s error=%s",
                connection.id,
                type(error).__name__,
            )


def _save_grant(
    connection_id: int,
    record: ConnectionRecord,
    grant: UnsavedGrant,
    db_session: Session,
) -> None:
    secret = record.secret
    refreshed = secret.model_copy(
        update={
            "access_token": grant.secret.access_token,
            "refresh_token": grant.secret.refresh_token or secret.refresh_token,
            "token_type": grant.secret.token_type or secret.token_type,
            "fields": {**secret.fields, **grant.secret.fields},
        }
    )
    current = _lock_if_unchanged(connection_id, secret, db_session)
    if current is None:
        return
    update_connection_secret__no_commit(
        db_session,
        current,
        secret=refreshed.model_dump(mode="json"),
        expires_at=grant.expires_at,
        granted_scopes=record.granted_scopes,
    )
    db_session.commit()
    keep_unsaved_grant(connection_id, secret, None)
    logger.info(
        "integration_connection.refresh.succeeded connection_id=%s", connection_id
    )


def _request_refreshed_grant(
    integration: Integration,
    connection: IntegrationConnection,
    record: ConnectionRecord,
) -> RefreshedGrant:
    """Reads the client settings in a session that ends before the request."""
    with get_session_with_current_tenant() as db_session:
        oauth_client = get_oauth_client(db_session, integration.id)
        if oauth_client is None:
            raise _RefreshTemporaryError("the integration has no OAuth client")
        config = (
            load_mcp_server_config(integration, db_session)
            if integration.kind is IntegrationKind.MCP
            else None
        )
    if integration.auth_method is IntegrationAuthMethod.CLIENT_CREDENTIALS:
        return _client_credentials_grant(oauth_client)
    if config is not None:
        return _refresh_with_mcp_sdk(
            integration, connection, record, oauth_client, config
        )
    return _refresh_with_token_url(record.secret, oauth_client)


def _client_credentials(
    oauth_client: IntegrationOAuthClient,
) -> tuple[str | None, str | None]:
    credentials = read_oauth_client(oauth_client)
    return credentials.client_id, credentials.client_secret


def _send_token_request(
    request: httpx.Request | httpx2.Request, *, mcp: bool
) -> httpx2.Response:
    """POST to a token endpoint through the SSRF guard, and read at most
    ``MAX_TOKEN_RESPONSE_BYTES`` of the answer: a member can set the token
    URL. An MCP token endpoint goes through the client of the MCP SDK, so a
    refresh trusts the same certificates and follows the same redirects as
    the sign-in. Another token endpoint must be https and gets no redirects.
    ``TimeoutError`` when the whole request takes too long: the limits of the
    client are for each read, so a slow answer could go on for days."""
    if not mcp:
        validate_oauth_endpoint_url(str(request.url), resolve_dns=False)
    sent = (
        request
        if isinstance(request, httpx2.Request)
        else httpx2.Request(
            request.method,
            str(request.url),
            headers=list(request.headers.multi_items()),
            content=request.content,
        )
    )
    timeout = httpx2.Timeout(_TOKEN_REQUEST_TIMEOUT_S)
    client = (
        mcp_ssrf_httpx_client_factory(timeout=timeout)
        if mcp
        else SSRFGuardAsyncClient(
            outbound_ssrf_params(get_security_settings().ssrf_protection_level),
            timeout=timeout,
            follow_redirects=False,
        )
    )

    async def _send() -> httpx2.Response:
        async with (
            asyncio.timeout(_TOKEN_REQUEST_TIMEOUT_S),
            ResponseBudget(MAX_TOKEN_RESPONSE_BYTES).attach(client) as bounded,
        ):
            response = await bounded.send(sent)
            await response.aread()
            return response

    return run_async_sync_no_cancel(_send())


def _expires_in(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        return float(value)
    except ValueError:
        return None


def _grant_from_token_response(
    request: httpx.Request | httpx2.Request,
    mcp: bool,
    *,
    client_credentials: bool = False,
) -> RefreshedGrant:
    try:
        response = _send_token_request(request, mcp=mcp)
    except TimeoutError as error:
        raise _RefreshTemporaryError("token request took too long") from error
    except (httpx.HTTPError, httpx2.HTTPError, OnyxError, ValueError) as error:
        raise _RefreshTemporaryError(f"token request failed: {error}") from error

    oauth_error, _ = oauth_error_from_response(
        response.content, response.headers.get("content-type")
    )
    if client_credentials and (
        (
            isinstance(oauth_error, str)
            and oauth_error in _CLIENT_CREDENTIALS_PERMANENT_ERRORS
        )
        or (response.status_code in _PERMANENT_REFRESH_STATUSES and oauth_error is None)
    ):
        detail = f" ({oauth_error})" if oauth_error else ""
        raise _RefreshPermanentError(CLIENT_CREDENTIALS_REJECTED_REASON + detail)
    if oauth_error == "invalid_grant" or (
        response.status_code in _PERMANENT_REFRESH_STATUSES and oauth_error is None
    ):
        detail = f" ({oauth_error})" if oauth_error else ""
        raise _RefreshPermanentError(
            f"The service refused to renew the sign-in{detail}. Reconnect."
        )
    if response.status_code != 200:
        raise _RefreshTemporaryError(f"token endpoint status {response.status_code}")
    if mcp:
        try:
            token = oauth_token_from_response(response.content)
        except ValidationError as error:
            raise _RefreshTemporaryError(
                "token response has no access token"
            ) from error
        return RefreshedGrant(
            secret=ConnectionSecret(
                access_token=token.access_token,
                refresh_token=token.refresh_token,
                token_type=token.token_type,
            ),
            expires_in=token.expires_in,
        )
    try:
        body = response.json()
    except ValueError as error:
        raise _RefreshTemporaryError("token endpoint returned no JSON") from error
    if not isinstance(body, dict):
        raise _RefreshTemporaryError("token endpoint returned no JSON object")
    access_token = body.get("access_token")
    if not isinstance(access_token, str) or not access_token:
        raise _RefreshTemporaryError("token response has no access token")
    refresh_token = body.get("refresh_token")
    token_type = body.get("token_type")
    return RefreshedGrant(
        secret=ConnectionSecret(
            access_token=access_token,
            refresh_token=refresh_token if isinstance(refresh_token, str) else None,
            token_type=token_type if isinstance(token_type, str) else None,
        ),
        expires_in=_expires_in(body.get("expires_in")),
    )


def _refresh_with_token_url(
    secret: ConnectionSecret, oauth_client: IntegrationOAuthClient
) -> RefreshedGrant:
    if not oauth_client.token_url:
        raise _RefreshTemporaryError("the OAuth client has no token URL")
    client_id, client_secret = _client_credentials(oauth_client)
    data: dict[str, str] = {
        "grant_type": "refresh_token",
        "refresh_token": secret.refresh_token or "",
    }
    if client_id:
        data["client_id"] = client_id
    data, headers = authenticate_token_request(
        data,
        configured=oauth_client.token_endpoint_auth_method,
        client_id=client_id,
        client_secret=client_secret,
    )
    request = httpx.Request(
        "POST",
        oauth_client.token_url,
        data=data,
        headers={**headers, "Accept": "application/json"},
    )
    return _grant_from_token_response(request, mcp=False)


def _client_credentials_grant(oauth_client: IntegrationOAuthClient) -> RefreshedGrant:
    """A new token from the client credentials grant (RFC 6749 4.4)."""
    client_id, client_secret = _client_credentials(oauth_client)
    if not oauth_client.token_url or not client_id or not client_secret:
        raise _RefreshPermanentError(
            "Add the token URL, the client ID and the client secret."
        )
    data = {"grant_type": "client_credentials", "client_id": client_id}
    if oauth_client.scopes:
        data["scope"] = " ".join(oauth_client.scopes)
    data, headers = authenticate_token_request(
        data,
        configured=oauth_client.token_endpoint_auth_method,
        client_id=client_id,
        client_secret=client_secret,
    )
    request = httpx.Request(
        "POST",
        oauth_client.token_url,
        data=data,
        headers={**headers, "Accept": "application/json"},
    )
    return _grant_from_token_response(request, mcp=True, client_credentials=True)


def _can_renew(integration: Integration, secret: ConnectionSecret) -> bool:
    return bool(secret.refresh_token) or (
        integration.auth_method is IntegrationAuthMethod.CLIENT_CREDENTIALS
    )


def _save_client_credentials_grant__no_commit(
    db_session: Session, integration_id: int, grant: RefreshedGrant
) -> IntegrationConnection:
    return upsert_connection__no_commit(
        db_session,
        integration_id=integration_id,
        user_id=None,
        secret=grant.secret.model_dump(mode="json"),
        expires_at=expiry_from_expires_in(grant.expires_in, datetime.now(timezone.utc)),
        granted_scopes=None,
    )


def connect_client_credentials__no_commit(
    integration: Integration, db_session: Session
) -> IntegrationConnection:
    """Get a token for the organization connection in the caller's session,
    so a create or a settings change checks the client settings before it
    commits. Raises when the token endpoint refuses them. Holds the client
    row until the caller commits, so a concurrent settings save cannot be
    overwritten with a token from the old settings."""
    oauth_client = get_oauth_client(db_session, integration.id, for_update=True)
    if oauth_client is None:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Add the token URL, the client ID and the client secret.",
        )
    try:
        grant = _client_credentials_grant(oauth_client)
    except _RefreshPermanentError as error:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, error.reason) from error
    except _RefreshTemporaryError as error:
        raise OnyxError(
            OnyxErrorCode.BAD_GATEWAY,
            f"Could not get a token from the token URL: {error}",
        ) from error
    return _save_client_credentials_grant__no_commit(db_session, integration.id, grant)


def _connect_client_credentials_under_lock(
    integration: Integration,
) -> ConnectionProblem | None:
    """Get the first token of the organization connection. Writes in its own
    session under the refresh lock, so concurrent calls make one request. A
    refused client sets Needs reconnect; a temporary error leaves no row."""
    try:
        with cache_shared_lock(
            connection_refresh_lock_name(integration.id, None),
            max_time_lock_held_s=REFRESH_LOCK_LEASE_S,
            wait_for_lock_s=_REFRESH_LOCK_WAIT_S,
            logger=logger,
        ):
            with get_session_with_current_tenant() as db_session:
                # A settings change holds this row until it commits.
                oauth_client = get_oauth_client(
                    db_session, integration.id, for_update=True
                )
                organization, _ = get_connection_with_organization(
                    db_session, integration.id, None
                )
                if organization is not None:
                    return None
                if oauth_client is None:
                    return ConnectionProblem(
                        code=ConnectionState.NOT_SET_UP,
                        reason=not_set_up_reason(integration),
                    )
                try:
                    grant = _client_credentials_grant(oauth_client)
                except _RefreshTemporaryError as error:
                    logger.warning(
                        "integration_connection.client_credentials.temporary "
                        "integration_id=%s error=%s",
                        integration.id,
                        error,
                    )
                    return ConnectionProblem(
                        code=ConnectionState.NOT_SET_UP,
                        reason=f"Onyx could not get a token for {integration.name}. "
                        "Try again later.",
                        retry_later=True,
                    )
                except _RefreshPermanentError as error:
                    connection = upsert_connection__no_commit(
                        db_session,
                        integration_id=integration.id,
                        user_id=None,
                        secret=ConnectionSecret().model_dump(mode="json"),
                        expires_at=None,
                        granted_scopes=None,
                    )
                    mark_connection_needs_reconnect__no_commit(
                        db_session, connection, error.reason
                    )
                    db_session.commit()
                    return None
                _save_client_credentials_grant__no_commit(
                    db_session, integration.id, grant
                )
                db_session.commit()
                logger.info(
                    "integration_connection.client_credentials.connected "
                    "integration_id=%s",
                    integration.id,
                )
    except CacheLockAcquisitionError:
        logger.info(
            "integration_connection.client_credentials.lock_contended "
            "integration_id=%s",
            integration.id,
        )
    return None


def onyx_client_entry_of(
    config: McpServerConfig, oauth_client: IntegrationOAuthClient
) -> CatalogIntegration | None:
    """The catalog entry of an MCP integration whose admin picked Onyx's own
    client, else None."""
    entry = catalog_entry_of(endpoint.url for endpoint in config.endpoints)
    return entry if uses_onyx_client(entry, oauth_client.provider_mode) else None


def mcp_sign_in_scopes(
    server_urls: Sequence[str], *, strict: bool = False
) -> tuple[list[str], bool]:
    """The scopes that a discovery sign-in of an MCP integration asks for:
    for each server that is on, the scopes that its catalog product declares,
    else the ones that the server asks for. And whether each server declares
    its scopes: only then is the list complete, because discovery is best
    effort. ``strict``: fail when a server cannot be read
    (``discover_servers_scopes``). Calls each server with no declared scopes,
    so the caller holds no database transaction."""
    declared: list[str] = []
    undeclared: list[str] = []
    for url in server_urls:
        match = catalog_product_of(url)
        if match is not None and match.product.scopes is not None:
            declared.extend(match.product.scopes)
        else:
            undeclared.append(url)
    discovered = run_async_sync_no_cancel(
        discover_servers_scopes(undeclared, strict=strict)
    )
    return list(dict.fromkeys([*declared, *discovered])), not undeclared


def sign_in_host(integration: Integration, db_session: Session) -> str | None:
    """Where the credentials go: the catalog entry, or the URLs of the MCP
    servers, on or off, or the OpenAPI server URL or the GraphQL endpoint URL.
    A server that an admin turns on or off keeps the host, so turning a
    server off keeps the connections."""
    if integration.kind is IntegrationKind.MCP:
        urls = sorted(
            server.server_url for server in list_mcp_servers(integration.id, db_session)
        )
        entry = catalog_entry_of(urls)
        if entry is not None:
            # A token of a catalog integration depends on its authorization
            # server and client, not on which products are on, so a product
            # change keeps the connections.
            return canonical_json_fingerprint(
                {
                    "catalog_key": entry.key,
                    "authorization_server": entry.authorization_server,
                }
            )
        if len(urls) <= 1:
            return urls[0] if urls else None
        return canonical_json_fingerprint({"mcp_server_urls": urls})
    destinations: dict[str, JsonValue] = {}
    api_app = get_api_app_for_integration(integration.id, db_session)
    if api_app is not None and api_app.openapi_document is not None:
        try:
            destinations["openapi_url"] = openapi_to_url(
                parse_openapi_document(api_app.openapi_document)
            )
        except ValueError:
            destinations["openapi_url"] = None
    elif api_app is not None and api_app.api_type is ApiAppType.GRAPHQL:
        destinations["graphql_url"] = api_app.base_url
    return canonical_json_fingerprint(destinations) if destinations else None


def _refresh_with_mcp_sdk(
    integration: Integration,
    connection: IntegrationConnection,
    record: ConnectionRecord,
    oauth_client: IntegrationOAuthClient,
    config: McpServerConfig,
) -> RefreshedGrant:
    endpoint = config.sign_in_endpoint
    if endpoint is None:
        raise _RefreshTemporaryError("the integration has no MCP server")
    storage = IntegrationTokenStorage(
        integration.id, connection.user_id, cimd_enabled=oauth_client.cimd_enabled
    )
    provider = make_integration_oauth_provider(
        integration_mcp_server_connection(endpoint, integration, oauth_client),
        storage,
    )
    try:
        request = run_async_sync_no_cancel(
            provider.build_refresh_request(
                oauth_token_from_secret(record.secret, record.granted_scopes)
            )
        )
    except Exception as error:
        raise _RefreshTemporaryError(f"could not build refresh: {error}") from error
    if request is None:
        raise _RefreshPermanentError(SIGN_IN_EXPIRED_REASON)
    return _grant_from_token_response(request, mcp=True)


_OAUTH_CLIENT_METHODS = frozenset(
    {IntegrationAuthMethod.OAUTH2, IntegrationAuthMethod.CLIENT_CREDENTIALS}
)


def mcp_catalog_entries(
    integration_ids: Collection[int], db_session: Session
) -> dict[int, CatalogIntegration | None]:
    """The catalog entry of each MCP integration, from its server URLs, in
    one query."""
    servers = list_mcp_servers_by_integration(integration_ids, db_session)
    return {
        integration_id: catalog_entry_of(
            server.server_url for server in servers.get(integration_id, [])
        )
        for integration_id in integration_ids
    }


def integration_catalog_entry(
    integration: Integration, db_session: Session
) -> CatalogIntegration | None:
    """The catalog entry of an integration, from the URLs of its MCP
    servers (``mcp_catalog_entries`` for many)."""
    if integration.kind is not IntegrationKind.MCP:
        return None
    return mcp_catalog_entries([integration.id], db_session)[integration.id]


def oauth_client_configured(
    integration: Integration,
    oauth_client: IntegrationOAuthClient | None,
    entry: CatalogIntegration | None,
) -> bool:
    """``entry``: the catalog entry of the integration (``mcp_catalog_entries``)."""
    if integration.auth_method not in _OAUTH_CLIENT_METHODS:
        return True
    if oauth_client is None:
        return False
    if integration.auth_method is IntegrationAuthMethod.CLIENT_CREDENTIALS:
        client_id, client_secret = _client_credentials(oauth_client)
        return bool(oauth_client.token_url and client_id and client_secret)
    client_id, _ = _client_credentials(oauth_client)
    if oauth_client.provider_mode is IntegrationOAuthProviderMode.ONYX:
        return uses_onyx_client(entry, oauth_client.provider_mode)
    if oauth_client.provider_mode is IntegrationOAuthProviderMode.DISCOVERY:
        # A catalog integration with no automatic registration needs a
        # client of its own.
        return not (
            entry is not None and entry.needs_oauth_client and client_id is None
        )
    return client_id is not None


def header_template_missing(integration: Integration) -> bool:
    """A per-user API key MCP server whose template the migration could not
    read: new users have no fields to fill. Users with an old connection keep
    its stored headers, so only the admin list treats it as not set up."""
    return (
        integration.kind is IntegrationKind.MCP
        and integration.auth_mode is IntegrationAuthMode.INDIVIDUAL
        and integration.auth_method is IntegrationAuthMethod.API_KEY
        and not integration.header_template
    )


def integration_status(
    integration: Integration, user: User | None, db_session: Session
) -> IntegrationStatus:
    return integration_statuses([integration], user, db_session)[integration.id]


def _reads_connections(integration: Integration) -> bool:
    if integration.auth_mode is IntegrationAuthMode.NONE:
        return _may_have_legacy_defaults(integration)
    return integration.auth_method is not IntegrationAuthMethod.ONYX_LOGIN or (
        _may_have_legacy_defaults(integration)
    )


def integration_statuses(
    integrations: Collection[Integration], user: User | None, db_session: Session
) -> dict[int, IntegrationStatus]:
    """The status of each integration for ``user`` (None: the organization
    connection). One query reads the OAuth clients and one the connections,
    for all integrations."""
    oauth_clients = get_oauth_clients(
        db_session,
        [
            integration.id
            for integration in integrations
            if integration.auth_method in _OAUTH_CLIENT_METHODS
        ],
    )
    entries = mcp_catalog_entries(
        [
            integration_id
            for integration_id, oauth_client in oauth_clients.items()
            if oauth_client.provider_mode.discovers
        ],
        db_session,
    )
    signed_in_user = _signed_in(user)
    connections = list_connections(
        db_session,
        [
            integration.id
            for integration in integrations
            if _reads_connections(integration)
        ],
        signed_in_user.id if signed_in_user is not None else None,
    )
    statuses: dict[int, IntegrationStatus] = {}
    for integration in integrations:
        if integration.auth_mode is not IntegrationAuthMode.NONE and (
            not oauth_client_configured(
                integration,
                oauth_clients.get(integration.id),
                entries.get(integration.id),
            )
        ):
            statuses[integration.id] = IntegrationStatus(
                state=ConnectionState.NOT_SET_UP,
                reason=not_set_up_reason(integration),
            )
            continue

        organization = connections.get((integration.id, None))
        user_row = (
            connections.get((integration.id, signed_in_user.id))
            if signed_in_user is not None
            else None
        )
        result = _resolve_by_mode(
            integration,
            signed_in_user,
            organization,
            user_row,
            db_session,
            refresh=False,
        )
        if _may_have_legacy_defaults(integration):
            result = _with_legacy_defaults(
                integration, signed_in_user, result, organization, user_row
            )
        statuses[integration.id] = (
            IntegrationStatus(state=result.code, reason=result.reason)
            if isinstance(result, ConnectionProblem)
            else IntegrationStatus(
                state=ConnectionState.CONNECTED,
                reason=None,
                uses_organization_connection=organization is not None
                and result.connection_id == organization.id,
            )
        )
    return statuses


def credential_field_keys(integration: Integration) -> list[str]:
    """The keys a person fills for an api_key connection: the stored
    credential fields, else the placeholders of the header template."""
    if integration.credential_fields:
        return [
            str(field["key"])
            for field in integration.credential_fields
            if isinstance(field.get("key"), str)
        ]
    return header_field_keys(integration.header_template or {})


def header_field_keys(header_template: Mapping[str, str]) -> list[str]:
    """The placeholders of a header template that a person fills, in
    order. ``user_email`` is filled by Onyx."""
    keys: list[str] = []
    for value in header_template.values():
        for match in _TEMPLATE_TOKEN_RE.finditer(value):
            key = match.group(1)
            if key is not None and key != "user_email" and key not in keys:
                keys.append(key)
    return keys


_LABEL_ACRONYMS = {"api": "API", "id": "ID", "url": "URL", "oauth": "OAuth"}


def default_credential_label(key: str) -> str:
    """A field name as a title-case field label: ``api_key`` reads "API Key"."""
    words = [
        _LABEL_ACRONYMS.get(word.lower(), word.capitalize())
        for word in key.replace("-", "_").split("_")
        if word
    ]
    return " ".join(words) if words else key


def credential_fields_json(
    fields: list[CredentialField] | None,
    header_template: Mapping[str, str] | None,
    stored: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]] | None:
    """The stored credential fields: the given fields, then a secret field
    for each other placeholder of the template."""
    if fields is not None:
        stored = [field.model_dump() for field in fields]
    if not header_template:
        return stored if fields is not None else None
    kept = {field.get("key"): field for field in stored or []}
    template_fields = [
        kept.get(key)
        or {"key": key, "label": default_credential_label(key), "secret": True}
        for key in header_field_keys(header_template)
    ]
    if fields is not None:
        listed = {field["key"] for field in stored or []}
        return [
            *(stored or []),
            *(f for f in template_fields if f["key"] not in listed),
        ]
    return template_fields or None


def check_connection_mode(integration: Integration, for_organization: bool) -> None:
    if for_organization != (integration.auth_mode is IntegrationAuthMode.SHARED):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"{integration.name} uses "
            + (
                "one connection for the organization."
                if integration.auth_mode is IntegrationAuthMode.SHARED
                else "a connection for each user."
            ),
        )


def _is_header_safe(value: str) -> bool:
    """Whether every HTTP client of Onyx can send ``value`` in a header:
    printable ASCII. httpx, the MCP client, encodes header text as ASCII."""
    return value.isascii() and value.isprintable()


def checked_credential_fields(
    integration: Integration, fields: Mapping[str, str]
) -> dict[str, str]:
    """The credential fields with no outer whitespace. Each field needs a
    value that an HTTP header can carry; other keys are refused."""
    keys = credential_field_keys(integration)
    unknown = sorted(set(fields) - set(keys))
    if unknown:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, "Unknown fields: " + ", ".join(unknown)
        )
    fields = {key: value.strip() for key, value in fields.items()}
    missing = [key for key in keys if not fields.get(key)]
    if missing:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, "Fill in: " + ", ".join(missing))
    unsendable = sorted(
        key for key, value in fields.items() if not _is_header_safe(value)
    )
    if unsendable:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "These fields have characters that cannot be sent: "
            + ", ".join(unsendable),
        )
    try:
        reject_masked_credentials(dict(fields))
    except ValueError as error:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, str(error)) from error
    return fields


def connect_with_fields__no_commit(
    integration: Integration,
    user: User | None,
    fields: Mapping[str, str],
    db_session: Session,
) -> None:
    """Save an api_key connection for ``user``, or for the organization when
    ``user`` is None. Each credential field needs a value; other keys are
    refused. The integration row lock orders the save with a settings
    change, which sets the connections to Needs reconnect."""
    lock_integration__no_commit(integration.id, db_session)
    if integration.auth_method is not IntegrationAuthMethod.API_KEY:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"{integration.name} does not sign in with an API key.",
        )
    check_connection_mode(integration, for_organization=user is None)
    fields = checked_credential_fields(integration, fields)
    upsert_connection__no_commit(
        db_session,
        integration_id=integration.id,
        user_id=user.id if user is not None else None,
        secret=ConnectionSecret(fields=dict(fields)).model_dump(mode="json"),
        expires_at=None,
        granted_scopes=None,
    )


def sign_in_settings_for(
    integration: Integration,
    oauth_client: IntegrationOAuthClient | None,
    host: str | None,
) -> SignInSettings:
    client_id, _ = (
        _client_credentials(oauth_client) if oauth_client is not None else (None, None)
    )
    return SignInSettings(
        auth_method=integration.auth_method,
        client_id=client_id,
        authorization_url=(
            oauth_client.authorization_url if oauth_client is not None else None
        ),
        token_url=oauth_client.token_url if oauth_client is not None else None,
        scopes=(
            sorted(oauth_client.scopes)
            if oauth_client is not None and oauth_client.scopes is not None
            else None
        ),
        host=host,
    )


def mark_sign_in_settings_changed(integration_id: int, db_session: Session) -> None:
    """Does not commit: the caller commits with the settings change."""
    mark_integration_connections_needs_reconnect__no_commit(
        db_session, integration_id, SIGN_IN_SETTINGS_CHANGED_REASON
    )
