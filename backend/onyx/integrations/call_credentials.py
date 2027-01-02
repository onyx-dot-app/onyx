"""The one credential check for a chat call of an integration action."""

from collections.abc import Mapping
from datetime import datetime, timezone
from uuid import UUID

from mcp.client.auth import OAuthClientProvider
from sqlalchemy.orm import Session

from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    IntegrationAuthMethod,
    IntegrationAuthMode,
)
from onyx.db.integration import get_integration_by_id
from onyx.db.integration_access import (
    load_user_integration_states,
    user_can_use_integration,
)
from onyx.db.integration_connection import (
    delete_connection__no_commit,
    get_connection_by_id,
    get_oauth_client,
    mark_connection_needs_reconnect__no_commit,
)
from onyx.db.mcp import get_mcp_server_by_id
from onyx.db.models import Integration, IntegrationConnection, User
from onyx.db.users import fetch_user_by_id
from onyx.integrations.connection_models import (
    SCOPE_INSUFFICIENT_REASON,
    SIGN_IN_REJECTED_REASON,
    ConnectionState,
    access_token_fingerprint,
    parse_scopes,
    read_connection,
    read_connection_secret,
    secret_fingerprint,
)
from onyx.integrations.connections import (
    REFRESH_SKEW,
    SIGN_IN_NOT_RENEWED,
    ConnectionProblem,
    MissingHeaderValueError,
    has_placeholder,
    mcp_sign_in_scopes,
    render_headers,
    renew_connection,
    resolve_connection,
    sign_in_host,
)
from onyx.integrations.integration_catalog import load_mcp_server_config
from onyx.integrations.models import CallCredentials, McpServerConfig
from onyx.server.features.mcp.models import MCPServerConnection, merge_mcp_headers
from onyx.server.features.mcp.oauth import (
    IntegrationTokenStorage,
    MCPReauthenticationRequired,
    integration_mcp_server_connection,
    make_integration_oauth_provider,
)

_TOKEN_METHODS = frozenset(
    {
        IntegrationAuthMethod.OAUTH2,
        IntegrationAuthMethod.ONYX_LOGIN,
        IntegrationAuthMethod.CLIENT_CREDENTIALS,
    }
)


def _fills_authorization(header_template: Mapping[str, str] | None) -> bool:
    """Whether the template fills Authorization from a placeholder, such as
    ``token {access_token}``."""
    return any(
        name.lower() == "authorization" and has_placeholder(value)
        for name, value in (header_template or {}).items()
    )


def resolve_call_credentials(
    integration: Integration,
    acting_user: User | None,
    db_session: Session,
    *,
    refresh: bool = True,
    connections: Mapping[tuple[int, UUID | None], IntegrationConnection] | None = None,
) -> CallCredentials | ConnectionProblem:
    """The headers for a call by ``acting_user`` (None or the anonymous user
    for a caller with no user), or why the call cannot authenticate. With
    ``refresh=False`` it only reads and never calls the service."""
    if acting_user is not None and acting_user.is_anonymous:
        acting_user = None
    resolved = resolve_connection(
        integration, acting_user, db_session, refresh=refresh, connections=connections
    )
    if isinstance(resolved, ConnectionProblem):
        return resolved
    try:
        headers = render_headers(
            integration.header_template,
            resolved.secret,
            extra_values=(
                {"user_email": acting_user.email} if acting_user is not None else None
            ),
        )
    except MissingHeaderValueError as error:
        return ConnectionProblem(
            code=ConnectionState.NEEDS_RECONNECT, reason=error.detail
        )
    secret = resolved.secret
    if (
        integration.auth_method in _TOKEN_METHODS
        and secret is not None
        and secret.access_token
        and not _fills_authorization(integration.header_template)
    ):
        headers = merge_mcp_headers(
            headers, {"Authorization": f"Bearer {secret.access_token}"}
        )
    return CallCredentials(
        integration_id=integration.id,
        auth_method=integration.auth_method,
        connection_id=resolved.connection_id,
        connection_user_id=(
            acting_user.id
            if integration.auth_mode is IntegrationAuthMode.INDIVIDUAL
            and acting_user is not None
            else None
        ),
        headers=headers,
        secret_fingerprint=resolved.secret_fingerprint,
        expires_at=resolved.expires_at,
        sign_in_host=(
            sign_in_host(integration, db_session)
            if integration.auth_method in _TOKEN_METHODS
            else None
        ),
    )


def signed_in(integration_id: int, user: User, db_session: Session) -> bool:
    """Whether the integration works for ``user``: the user has access, and
    its sign-in resolves. It only reads: a renewable token counts, and the
    call renews it."""
    integration = get_integration_by_id(integration_id, db_session)
    # An admin made it Not available: no chat gets its tools.
    return (
        integration is not None
        and bool(load_user_integration_states([user.id], db_session, [integration_id]))
        and not isinstance(
            resolve_call_credentials(integration, user, db_session, refresh=False),
            ConnectionProblem,
        )
    )


def credentials_near_expiry(credentials: CallCredentials) -> bool:
    """Whether the bearer token of a token method expires within the refresh
    window, so a call must resolve the credential again."""
    return (
        credentials.auth_method in _TOKEN_METHODS
        and credentials.expires_at is not None
        and credentials.expires_at - datetime.now(timezone.utc) <= REFRESH_SKEW
    )


_SETTINGS_CHANGED = ConnectionProblem(
    code=ConnectionState.NOT_SET_UP,
    reason="The integration settings changed during this chat. Send the message again.",
)


def mcp_server_problem(mcp_server_id: int, server_url: str) -> ConnectionProblem | None:
    """A problem when the MCP server of a tool is gone, off, or has another
    URL than ``server_url``, the one the tool sends to. A chat run keeps
    its tools, so each call checks its server: a server that goes off or
    moves keeps the sign-in host and the connections."""
    with get_session_with_current_tenant() as db_session:
        try:
            server = get_mcp_server_by_id(mcp_server_id, db_session)
        except ValueError:
            return _SETTINGS_CHANGED
        if not server.enabled or server.server_url != server_url:
            return _SETTINGS_CHANGED
    return None


def _load_for_call(
    integration_id: int, acting_user_id: UUID | None, db_session: Session
) -> tuple[Integration, User | None] | ConnectionProblem:
    """The integration and the caller, or a problem when the caller no
    longer has access to the integration."""
    integration = get_integration_by_id(integration_id, db_session)
    acting_user = (
        fetch_user_by_id(db_session, acting_user_id)
        if acting_user_id is not None
        else None
    )
    if integration is None or not user_can_use_integration(
        db_session,
        integration.id,
        acting_user.id if acting_user is not None else None,
    ):
        return ConnectionProblem(
            code=ConnectionState.NOT_SET_UP,
            reason="The integration is no longer available.",
        )
    return integration, acting_user


def _renew_and_resolve(
    credentials: CallCredentials, acting_user_id: UUID | None
) -> CallCredentials | ConnectionProblem:
    with get_session_with_current_tenant() as db_session:
        loaded = _load_for_call(credentials.integration_id, acting_user_id, db_session)
        if isinstance(loaded, ConnectionProblem):
            return loaded
        integration, acting_user = loaded
        stored = resolve_call_credentials(
            integration, acting_user, db_session, refresh=False
        )
        if isinstance(stored, ConnectionProblem) or (
            stored.connection_id is None and credentials_near_expiry(stored)
        ):
            # The first token of a client credentials app, and an Onyx login.
            return resolve_call_credentials(integration, acting_user, db_session)
    if stored.connection_id is None or not credentials_near_expiry(stored):
        return stored
    # A token request can take long, so this call holds no session during it.
    renew_connection(stored.connection_id, stored.connection_user_id, integration)
    with get_session_with_current_tenant() as db_session:
        # The access can change while the token request runs.
        loaded = _load_for_call(credentials.integration_id, acting_user_id, db_session)
        if isinstance(loaded, ConnectionProblem):
            return loaded
        renewed = resolve_call_credentials(*loaded, db_session, refresh=False)
    if (
        not isinstance(renewed, ConnectionProblem)
        and renewed.expires_at is not None
        and renewed.expires_at <= datetime.now(timezone.utc)
    ):
        return SIGN_IN_NOT_RENEWED
    return renewed


def resolve_fresh_call_credentials(
    credentials: CallCredentials, acting_user_id: UUID | None
) -> CallCredentials | ConnectionProblem:
    """``resolve_call_credentials`` in sessions of its own, for a call that
    runs after construction. A problem when the caller no longer has access
    to the integration, and when the endpoint changed since ``credentials``:
    the call still sends to the old one."""
    fresh = _renew_and_resolve(credentials, acting_user_id)
    if (
        not isinstance(fresh, ConnectionProblem)
        and fresh.sign_in_host != credentials.sign_in_host
    ):
        return _SETTINGS_CHANGED
    return fresh


def mcp_oauth_server(
    integration: Integration,
    credentials: CallCredentials,
    config: McpServerConfig,
    db_session: Session,
) -> MCPServerConnection | None:
    """The server settings for the MCP SDK provider that refreshes an OAuth2
    token during a call, for the sign-in server. A caller copies it with the
    id and URL of the server that it calls, so a 401 of any server asks for a
    new sign-in. None for other methods. The caller leaves it out for SSE,
    where the refresh before the call (``resolve_connection``) does the job,
    and for a listing that must not renew the token."""
    if credentials.auth_method is not IntegrationAuthMethod.OAUTH2:
        return None
    endpoint = config.sign_in_endpoint
    oauth_client = get_oauth_client(db_session, integration.id)
    if endpoint is None or oauth_client is None:
        return None
    return integration_mcp_server_connection(endpoint, integration, oauth_client)


def mcp_oauth_provider(
    server: MCPServerConnection, credentials: CallCredentials
) -> OAuthClientProvider:
    def check_destination(db_session: Session) -> None:
        # The token was read first: a reconnect to a new endpoint commits
        # after the endpoint change, so this read sees that change.
        integration = get_integration_by_id(credentials.integration_id, db_session)
        if (
            integration is None
            or sign_in_host(integration, db_session) != credentials.sign_in_host
        ):
            raise MCPReauthenticationRequired()

    return make_integration_oauth_provider(
        server,
        IntegrationTokenStorage(
            credentials.integration_id,
            credentials.connection_user_id,
            check_destination=check_destination,
        ),
    )


def scope_step_up(
    credentials: CallCredentials, *, rejected_token_fingerprint: str | None
) -> list[str]:
    """A server refused the OAuth2 token of a call for a missing scope. When
    the next sign-in would ask for scopes that the connection was not
    granted, the connection needs that sign-in: those scopes, and it is set
    to Needs reconnect as ``mark_credential_rejected`` does. Empty when the
    next sign-in asks for nothing more: the OAuth client or the admin does
    not allow the scope, and a new sign-in would not help. Calls the
    servers, on this error path only."""
    if (
        credentials.auth_method is not IntegrationAuthMethod.OAUTH2
        or credentials.connection_id is None
    ):
        return []
    with get_session_with_current_tenant() as db_session:
        integration = get_integration_by_id(credentials.integration_id, db_session)
        oauth_client = get_oauth_client(db_session, credentials.integration_id)
        connection = get_connection_by_id(db_session, credentials.connection_id)
        if integration is None or oauth_client is None or connection is None:
            return []
        granted = set(read_connection(connection).granted_scopes or [])
        discovery = oauth_client.provider_mode.discovers
        stored_scopes = list(oauth_client.scopes or [])
        config = load_mcp_server_config(integration, db_session)
        server_urls = [endpoint.url for endpoint in config.enabled_endpoints]
    # Discovery calls the servers, after the session is closed.
    requested = mcp_sign_in_scopes(server_urls)[0] if discovery else stored_scopes
    missing = [scope for scope in parse_scopes(requested) or [] if scope not in granted]
    if not missing or not mark_credential_rejected(
        credentials,
        rejected_token_fingerprint=rejected_token_fingerprint,
        reason=SCOPE_INSUFFICIENT_REASON,
    ):
        return []
    return missing


def mark_credential_rejected(
    credentials: CallCredentials,
    *,
    rejected_token_fingerprint: str | None = None,
    reason: str = SIGN_IN_REJECTED_REASON,
) -> bool:
    """Set Needs reconnect on an API key or OAuth2 connection that the
    service rejected, when the row still holds the secret the call sent. A
    client credentials token is deleted instead, so the next call gets a new
    one. ``rejected_token_fingerprint``: the access token that the server
    rejected, which can be a token that the call renewed. True when the
    connection now needs a reconnect."""
    if (
        credentials.auth_method
        not in (
            IntegrationAuthMethod.API_KEY,
            IntegrationAuthMethod.OAUTH2,
            IntegrationAuthMethod.CLIENT_CREDENTIALS,
        )
        or credentials.connection_id is None
    ):
        return False
    client_credentials = (
        credentials.auth_method is IntegrationAuthMethod.CLIENT_CREDENTIALS
    )
    with get_session_with_current_tenant() as db_session:
        # A client credentials save writes the token in its own open
        # transaction and then loads the tools; waiting for that row here
        # would block the save forever. The save replaces the token anyway.
        connection = get_connection_by_id(
            db_session,
            credentials.connection_id,
            for_update=True,
            skip_locked=client_credentials,
        )
        if connection is None:
            return False
        secret = read_connection_secret(connection)
        if rejected_token_fingerprint is not None:
            still_current = (
                secret.access_token is not None
                and access_token_fingerprint(secret.access_token)
                == rejected_token_fingerprint
            )
        else:
            still_current = secret_fingerprint(secret) == credentials.secret_fingerprint
        if not still_current:
            return False
        if client_credentials:
            delete_connection__no_commit(
                db_session, credentials.integration_id, connection.user_id
            )
            db_session.commit()
            return False
        mark_connection_needs_reconnect__no_commit(db_session, connection, reason)
        db_session.commit()
        return True
