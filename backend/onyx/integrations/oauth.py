"""The one OAuth sign-in flow for every integration. Endpoints come from the
OAuth client: the URLs an admin entered, a built-in provider, or the MCP SDK."""

import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import NoReturn
from uuid import UUID

import requests
from mcp.client.auth import PKCEParameters
from mcp.client.auth.exceptions import OAuthFlowError
from mcp.client.auth.oauth2 import OAuthContext
from mcp.client.auth.utils import validate_authorization_response_iss
from mcp.shared.auth import OAuthMetadata
from pydantic import AnyUrl
from sqlalchemy.orm import Session

from onyx.auth.oauth_token_manager import (
    TokenEndpointError,
    exchange_oauth_code_for_token,
    validate_oauth_endpoint_url,
)
from onyx.auth.pkce import generate_pkce_pair
from onyx.cache.factory import get_cache_backend
from onyx.configs.app_configs import WEB_DOMAIN
from onyx.db.enums import (
    IntegrationAuthMethod,
    IntegrationAuthMode,
    IntegrationKind,
    IntegrationOAuthProviderMode,
    MCPTransport,
)
from onyx.db.integration import (
    get_integration_by_id,
    lock_integration__no_commit,
)
from onyx.db.integration_connection import (
    delete_connection__no_commit,
    get_connection,
    get_oauth_client,
    upsert_connection__no_commit,
)
from onyx.db.models import Integration, IntegrationOAuthClient, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations import broker_client, broker_flow, broker_lifecycle
from onyx.integrations.access import set_member_on__no_commit
from onyx.integrations.connection_models import (
    ConnectionSecret,
    IntegrationMCPAttempt,
    IntegrationOAuthAttemptPayload,
    IntegrationOAuthCallbackResult,
    parse_scopes,
    read_connection_secret,
    read_oauth_client,
    secret_fingerprint,
)
from onyx.integrations.connections import (
    broker_binding,
    integration_catalog_entry,
    literal_headers,
    mcp_sign_in_scopes,
    not_set_up_reason,
    oauth_client_configured,
    onyx_client_entry_of,
    sign_in_host,
    sign_in_settings_for,
)
from onyx.integrations.integration_catalog import load_mcp_server_config
from onyx.integrations.kinds.mcp_server import prepare_mcp_actions_fetch
from onyx.integrations.models import McpEndpoint, McpServerConfig
from onyx.integrations.service import (
    fetch_and_save_unloaded_mcp_actions,
    get_viewable_integration,
    manages_integration,
    owns_private_integration,
    save_unloaded_mcp_actions__no_commit,
)
from onyx.oauth.authorization_attempt import (
    AuthorizationAttemptStore,
    canonical_json_fingerprint,
    generate_authorization_state,
)
from onyx.oauth.protocol import OAuthFlowParams, build_authorization_url
from onyx.server.features.mcp.client import (
    is_server_refusal,
    plain_line,
    server_message,
)
from onyx.server.features.mcp.client_metadata import mcp_oauth_redirect_uri
from onyx.server.features.mcp.credentials import (
    mcp_oauth_client_information_fingerprint,
)
from onyx.server.features.mcp.models import MCPPendingOAuthAuthorization
from onyx.server.features.mcp.oauth import (
    IntegrationTokenStorage,
    MCPClientRegistrationConflict,
    OnyxOAuthClientProvider,
    TokenExchangeFailed,
    TokenExchangeRefused,
    TokenResponseUnreadable,
    integration_mcp_server_connection,
    make_integration_oauth_provider,
    oauth_error_from_response,
)
from onyx.server.features.mcp.oauth_discovery import oauth_setup_error
from onyx.server.features.mcp.oauth_flow import (
    OAuthAuthorizationRedirect,
    run_oauth_discovery,
    validate_client_metadata_authorization,
)
from onyx.utils.logger import setup_logger
from onyx.utils.threadpool_concurrency import run_async_sync_no_cancel
from onyx.utils.url import SSRFException

logger = setup_logger()

# The redirect URI of an API integration with manual OAuth settings.
_MANUAL_REDIRECT_URI = f"{WEB_DOMAIN}/oauth-config/callback"


_MAX_PROVIDER_ERROR_LENGTH = 1024

INTEGRATION_OAUTH_ATTEMPTS = AuthorizationAttemptStore(
    cache_backend_provider=get_cache_backend,
    namespace="integration",
    payload_type=IntegrationOAuthAttemptPayload,
)


def integration_oauth_redirect_uri(integration: Integration) -> str:
    if integration.kind is IntegrationKind.MCP:
        return mcp_oauth_redirect_uri()
    return _MANUAL_REDIRECT_URI


def _configuration_fingerprint(
    integration: Integration,
    oauth_client: IntegrationOAuthClient,
    for_organization: bool,
    db_session: Session,
) -> str:
    settings = sign_in_settings_for(
        integration, oauth_client, sign_in_host(integration, db_session)
    )
    if oauth_client.provider_mode.discovers:
        # The sign-in itself registers the client and stores the scopes.
        settings = settings.model_copy(update={"client_id": None, "scopes": None})
    return canonical_json_fingerprint(
        {
            "integration_id": integration.id,
            "auth_mode": integration.auth_mode.value,
            "provider_mode": oauth_client.provider_mode.value,
            "for_organization": for_organization,
            "redirect_uri": integration_oauth_redirect_uri(integration),
            "settings": settings.model_dump(mode="json"),
        }
    )


def _check_may_connect(
    integration: Integration, user: User, token_may_manage: bool, db_session: Session
) -> bool:
    """Returns whether the connection is the organization connection.
    ``token_may_manage`` is False when the token of the request does not
    allow Manage actions."""
    if user.is_anonymous:
        raise OnyxError(OnyxErrorCode.UNAUTHENTICATED, "Sign in to Onyx first.")
    if integration.auth_method is not IntegrationAuthMethod.OAUTH2:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"{integration.name} does not use OAuth sign-in.",
        )
    if integration.auth_mode is IntegrationAuthMode.SHARED:
        if not token_may_manage or not manages_integration(
            user, integration, db_session
        ):
            raise OnyxError(
                OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
                f"Only an admin can connect {integration.name} for the organization.",
            )
        return True
    if integration.auth_mode is IntegrationAuthMode.INDIVIDUAL:
        return False
    raise OnyxError(
        OnyxErrorCode.INVALID_INPUT, f"{integration.name} needs no sign-in."
    )


def _not_set_up_error(integration: Integration) -> OnyxError:
    return OnyxError(OnyxErrorCode.INVALID_INPUT, not_set_up_reason(integration))


def _oauth_client_or_raise(
    integration: Integration, db_session: Session
) -> IntegrationOAuthClient:
    oauth_client = get_oauth_client(db_session, integration.id)
    if oauth_client is None:
        raise _not_set_up_error(integration)
    return oauth_client


def _client_id_and_secret(
    integration: Integration, oauth_client: IntegrationOAuthClient
) -> tuple[str, str | None]:
    credentials = read_oauth_client(oauth_client)
    if not credentials.client_id:
        raise _not_set_up_error(integration)
    return credentials.client_id, credentials.client_secret


def _manual_urls(
    integration: Integration, oauth_client: IntegrationOAuthClient
) -> tuple[str, str]:
    """The authorization and token URLs that the admin entered."""
    if not oauth_client.authorization_url or not oauth_client.token_url:
        raise _not_set_up_error(integration)
    return oauth_client.authorization_url, oauth_client.token_url


def _manual_authorization_url(
    integration: Integration,
    oauth_client: IntegrationOAuthClient,
    client_id: str,
    redirect_uri: str,
    state: str,
    code_challenge: str | None,
    resource: str | None = None,
) -> str:
    authorization_url, _ = _manual_urls(integration, oauth_client)
    return build_authorization_url(
        authorization_url=authorization_url,
        client_id=client_id,
        redirect_uri=redirect_uri,
        state=state,
        scope=" ".join(oauth_client.scopes) if oauth_client.scopes else None,
        additional_params=oauth_client.additional_params,
        code_challenge=code_challenge,
        resource=resource,
    )


def _store_attempt(
    user: User,
    state: str,
    attempt: IntegrationOAuthAttemptPayload,
    code_verifier: str | None,
    mcp: IntegrationMCPAttempt | None = None,
) -> None:
    INTEGRATION_OAUTH_ATTEMPTS.store(
        owner_id=str(user.id),
        state=state,
        payload=attempt.model_copy(update={"code_verifier": code_verifier, "mcp": mcp}),
    )


def _mcp_config_or_raise(
    integration: Integration, db_session: Session
) -> tuple[McpServerConfig, McpEndpoint]:
    config = load_mcp_server_config(integration, db_session)
    endpoint = config.sign_in_endpoint
    if endpoint is None:
        raise OnyxError(
            OnyxErrorCode.NOT_FOUND, f"{integration.name} has no MCP server."
        )
    return config, endpoint


def _owner_id(user: User, for_organization: bool) -> UUID | None:
    return None if for_organization else user.id


def start_integration_oauth(
    integration: Integration,
    user: User,
    db_session: Session,
    return_path: str | None = None,
    *,
    session_id: str | None = None,
    token_may_manage: bool = True,
) -> str:
    for_organization = _check_may_connect(
        integration, user, token_may_manage, db_session
    )
    oauth_client = _oauth_client_or_raise(integration, db_session)
    if not oauth_client_configured(
        integration, oauth_client, integration_catalog_entry(integration, db_session)
    ):
        raise _not_set_up_error(integration)
    attempt = IntegrationOAuthAttemptPayload(
        integration_id=integration.id,
        for_organization=for_organization,
        configuration_fingerprint=_configuration_fingerprint(
            integration, oauth_client, for_organization, db_session
        ),
        return_path=return_path,
    )
    client = broker_flow.for_integration(integration, db_session)
    if client is not None:
        state = generate_authorization_state()
        with _broker_errors():
            connection = _broker_connection(
                integration, user, session_id, attempt, db_session
            )
            url = broker_flow.begin(
                client, connection, state=state, db_session=db_session
            )
        _store_attempt(user, state, attempt.model_copy(update={"broker": True}), None)
        # The waiting Onyx tab matches its popup by state.
        return f"{url}?state={state}"
    if integration.kind is IntegrationKind.MCP:
        return _start_mcp(integration, oauth_client, user, attempt, db_session)

    state = generate_authorization_state()
    redirect_uri = integration_oauth_redirect_uri(integration)
    client_id, _ = _client_id_and_secret(integration, oauth_client)
    code_verifier, code_challenge = (
        generate_pkce_pair() if oauth_client.pkce else (None, None)
    )
    authorization_url = _manual_authorization_url(
        integration, oauth_client, client_id, redirect_uri, state, code_challenge
    )
    _store_attempt(user, state, attempt, code_verifier)
    return authorization_url


def _registration_conflict(error: BaseException) -> bool:
    if isinstance(error, MCPClientRegistrationConflict):
        return True
    if isinstance(error, BaseExceptionGroup):
        return any(_registration_conflict(child) for child in error.exceptions)
    return False


def _start_mcp(
    integration: Integration,
    oauth_client: IntegrationOAuthClient,
    user: User,
    attempt: IntegrationOAuthAttemptPayload,
    db_session: Session,
) -> str:
    config, endpoint = _mcp_config_or_raise(integration, db_session)
    server = integration_mcp_server_connection(endpoint, integration, oauth_client)
    owner_id = _owner_id(user, attempt.for_organization)
    cimd_enabled = oauth_client.cimd_enabled

    def storage() -> IntegrationTokenStorage:
        return IntegrationTokenStorage(
            integration.id,
            owner_id,
            load_stored_tokens=False,
            cimd_enabled=cimd_enabled,
            check_settings_unchanged=lambda session: _lock_and_check_settings_unchanged(
                integration.id, attempt, session
            ),
            replace_client_on_issuer_change=True,
        )

    if not oauth_client.provider_mode.discovers:
        client_information = run_async_sync_no_cancel(storage().get_client_info())
        if client_information is None or not client_information.client_id:
            raise _not_set_up_error(integration)
        state = generate_authorization_state()
        pkce = PKCEParameters.generate()
        redirect_uri = mcp_oauth_redirect_uri()
        try:
            authorization_url = _manual_authorization_url(
                integration,
                oauth_client,
                client_information.client_id,
                redirect_uri,
                state,
                pkce.code_challenge,
                resource=server.server_url,
            )
        except ValueError as error:
            raise OnyxError(OnyxErrorCode.INVALID_INPUT, str(error)) from error
        _store_attempt(
            user,
            state,
            attempt,
            pkce.code_verifier,
            IntegrationMCPAttempt(
                redirect_uri=AnyUrl(redirect_uri),
                client_information_fingerprint=(
                    mcp_oauth_client_information_fingerprint(client_information)
                ),
                scope=" ".join(oauth_client.scopes) if oauth_client.scopes else None,
                resource=AnyUrl(server.server_url),
            ),
        )
        return authorization_url

    async def persist_attempt(
        authorization: MCPPendingOAuthAuthorization, context: OAuthContext
    ) -> None:
        client_info = context.client_info
        if client_info is None:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "MCP OAuth discovery did not produce client registration information.",
            )
        await validate_client_metadata_authorization(
            authorization.authorization_url, client_info.client_id
        )
        redirect_uris = context.client_metadata.redirect_uris
        if not redirect_uris:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "MCP OAuth discovery did not produce a redirect URI.",
            )
        if onyx_entry is not None and (
            context.oauth_metadata is None
            or str(context.oauth_metadata.issuer).rstrip("/")
            != (onyx_entry.authorization_server or "").rstrip("/")
        ):
            # Onyx's client secret goes only to the vendor's own server.
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                f"{integration_name} sent the sign-in to an authorization server "
                "that Onyx's client does not use.",
            )
        _store_attempt(
            user,
            authorization.state,
            attempt,
            authorization.code_verifier,
            IntegrationMCPAttempt(
                redirect_uri=redirect_uris[0],
                client_information_fingerprint=(
                    mcp_oauth_client_information_fingerprint(client_info)
                ),
                protected_resource_metadata=context.protected_resource_metadata,
                oauth_metadata=context.oauth_metadata,
                authorization_server_url=context.auth_server_url,
                protocol_version=context.protocol_version,
                scope=context.client_metadata.scope,
            ),
        )

    onyx_entry = onyx_client_entry_of(config, oauth_client)
    if (
        oauth_client.provider_mode is IntegrationOAuthProviderMode.ONYX
        and onyx_entry is None
    ):
        raise _not_set_up_error(integration)
    integration_name = integration.name
    discovery_headers = {
        name: value
        for name, value in literal_headers(integration.header_template).items()
        if name.lower() != "authorization"
    }
    # The rest calls the servers: no transaction stays open meanwhile.
    db_session.commit()
    # One consent covers every server that is on.
    requested_scopes, complete = mcp_sign_in_scopes(
        [endpoint.url for endpoint in config.enabled_endpoints],
        onyx=onyx_entry is not None,
    )
    # Onyx's client asks for nothing past its approved scopes.
    allowed_scopes = requested_scopes if complete or onyx_entry is not None else None

    async def discover() -> str:
        provider = make_integration_oauth_provider(
            server,
            storage(),
            authorization_request_handler=persist_attempt,
            requested_scopes=requested_scopes,
            allowed_scopes=allowed_scopes,
        )
        result = await run_oauth_discovery(
            oauth_provider=provider,
            server_url=server.server_url,
            connection_headers=discovery_headers,
            transport=MCPTransport.STREAMABLE_HTTP,
        )
        if not isinstance(result, OAuthAuthorizationRedirect):
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "OAuth auto-discovery did not produce an authorization redirect.",
            )
        return result.url

    try:
        try:
            return run_async_sync_no_cancel(discover())
        except Exception as error:
            if isinstance(error, OnyxError) or not _registration_conflict(error):
                raise
            logger.info("Concurrent MCP client registration won; retrying")
        return run_async_sync_no_cancel(discover())
    except OnyxError:
        raise
    except Exception as error:
        logger.warning(
            "Integration OAuth discovery failed for integration %s", integration.id
        )
        raise oauth_setup_error(error) from error


def complete_integration_oauth(
    code: str | None,
    state: str,
    user: User,
    db_session: Session,
    *,
    ticket: str | None = None,
    iss: str | None = None,
    error: str | None = None,
    error_description: str | None = None,
    session_id: str | None = None,
    token_may_manage: bool = True,
) -> IntegrationOAuthCallbackResult:
    """Completes a sign-in from the parameters of the authorization response.
    A provider error consumes the attempt and raises with the provider's
    reason."""
    payload = INTEGRATION_OAUTH_ATTEMPTS.consume(
        owner_id=str(user.id), state=state
    ).payload
    integration = get_integration_by_id(payload.integration_id, db_session)
    if integration is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "The integration no longer exists.")
    for_organization = _check_may_connect(
        integration, user, token_may_manage, db_session
    )
    if for_organization != payload.for_organization:
        _raise_settings_changed()
    oauth_client = _check_settings_unchanged(integration, payload, db_session)
    if payload.broker is True:
        with _broker_errors():
            if (
                code is not None
                or iss is not None
                or error_description is not None
                or (ticket is None and error != "access_denied")
                or (ticket is not None and error is not None)
            ):
                raise broker_client.BrokerRejected
            _complete_broker(
                integration,
                payload,
                user,
                db_session,
                session_id,
                state,
                ticket,
                token_may_manage,
            )
        return IntegrationOAuthCallbackResult(
            integration_id=integration.id,
            for_organization=for_organization,
            return_path=payload.return_path,
        )
    if ticket is not None:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, "Unexpected sign-in ticket.")
    issuer_metadata = (
        payload.mcp.oauth_metadata
        if payload.mcp is not None and oauth_client.provider_mode.discovers
        else None
    )
    # An error response can omit iss (RFC 6749 section 4.1.2.1), but an error
    # that names a different server is not shown.
    if issuer_metadata is not None and (iss is not None or not error):
        _check_response_issuer(integration, issuer_metadata, iss)
    if error:
        error = _single_line(error)
        logger.warning(
            "The provider of integration %s returned OAuth error %s: %s",
            integration.id,
            error,
            _single_line(error_description or ""),
        )
        raise _provider_refused(integration, error, error_description, user, db_session)
    if not code:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"{integration.name} returned no authorization code.",
        )
    owner_id = _owner_id(user, for_organization)

    try:
        if integration.kind is IntegrationKind.MCP:
            # The token storage saves the grant in a session of its own.
            _complete_mcp(
                integration, oauth_client, payload, owner_id, code, db_session
            )
        else:
            _complete_manual(
                integration, oauth_client, payload, owner_id, code, db_session
            )
    except TokenExchangeFailed as failed:
        logger.warning(
            "The code exchange of integration %s gave no token: %s",
            integration.id,
            failed.cause,
        )
        raise _sign_in_failed(integration, failed, user, db_session) from failed
    if integration.kind is IntegrationKind.MCP:
        _check_mcp_sign_in(integration, owner_id, user, db_session)
    else:
        if owner_id is not None:
            set_member_on__no_commit(owner_id, integration, True, db_session)
        db_session.commit()
    return IntegrationOAuthCallbackResult(
        integration_id=integration.id,
        for_organization=for_organization,
        return_path=payload.return_path,
    )


@contextmanager
def _broker_errors() -> Iterator[None]:
    try:
        yield
    except broker_client.PaidAccessRequired:
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "Managed Google sign-in requires a paid subscription or an active trial.",
        ) from None
    except broker_client.BrokerUnavailable:
        raise OnyxError(
            OnyxErrorCode.SERVICE_UNAVAILABLE,
            "Google sign-in is temporarily unavailable. Try again.",
        ) from None
    except broker_client.BrokerRejected:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Google sign-in failed. Start again in the same browser.",
        ) from None


def _broker_connection(
    integration: Integration,
    user: User,
    session_id: str | None,
    payload: IntegrationOAuthAttemptPayload,
    db_session: Session,
) -> broker_flow.Connection:
    if not session_id:
        raise broker_client.BrokerRejected
    return broker_flow.Connection(
        user_id=user.id,
        session_id=session_id,
        integration_id=integration.id,
        configuration_fingerprint=payload.configuration_fingerprint,
        server_urls=broker_flow.urls(integration, db_session),
    )


def _complete_broker(
    integration: Integration,
    payload: IntegrationOAuthAttemptPayload,
    user: User,
    db_session: Session,
    session_id: str | None,
    state: str,
    ticket: str | None,
    token_may_manage: bool,
) -> None:
    client = broker_flow.for_integration(integration, db_session)
    if client is None:
        _raise_settings_changed()
    get_viewable_integration(user, integration.id, db_session)
    connection = _broker_connection(integration, user, session_id, payload, db_session)
    grant = broker_flow.complete(client, connection, state=state, ticket=ticket)
    if grant is None:
        raise _provider_refused(integration, "access_denied", None, user, db_session)

    target = load_mcp_server_config(integration, db_session)
    token = grant.access_token.get_secret_value()
    # The unconfirmed grant expires automatically if validation or commit fails.
    try:
        listing = prepare_mcp_actions_fetch(
            integration,
            user,
            db_session,
            pending_google=(target, connection.server_urls, token),
        )()
    except OnyxError:
        raise
    except Exception:
        raise OnyxError(
            OnyxErrorCode.BAD_GATEWAY, "Could not load Google tools. Try again."
        ) from None
    db_session.expire_all()
    _lock_and_check_settings_unchanged(connection.integration_id, payload, db_session)
    integration = get_viewable_integration(user, connection.integration_id, db_session)
    if (
        _check_may_connect(integration, user, token_may_manage, db_session)
        != payload.for_organization
        or load_mcp_server_config(integration, db_session) != target
    ):
        _raise_settings_changed()
    owner_id = _owner_id(user, payload.for_organization)
    stored = upsert_connection__no_commit(
        db_session,
        integration_id=integration.id,
        user_id=owner_id,
        secret=ConnectionSecret(
            access_token=token,
            token_type="Bearer",
            broker_grant_id=grant.grant_id,
            broker_credential=grant.credential.get_secret_value(),
            broker_binding=broker_binding(client, connection.server_urls),
        ).model_dump(mode="json"),
        expires_at=datetime.fromtimestamp(grant.expires_at, tz=timezone.utc),
        granted_scopes=list(grant.scopes),
    )
    if owner_id is not None:
        set_member_on__no_commit(owner_id, integration, True, db_session)
    save_unloaded_mcp_actions__no_commit(integration, listing, db_session)
    connection_id = stored.id
    db_session.commit()
    broker_lifecycle.confirm(connection_id)


def _check_mcp_sign_in(
    integration: Integration, owner_id: UUID | None, user: User, db_session: Session
) -> None:
    """Ask the MCP servers for their tools with the new sign-in, and load
    the actions of a server that has none. When every server refuses the
    sign-in, the connection is deleted and the sign-in fails with the
    server's reason. A server that does not answer, fails with a 5xx or
    limits requests keeps the sign-in. The token is seconds old, so the
    listing does not renew a token that a server refuses."""
    connection = get_connection(db_session, integration.id, owner_id)
    checked = (
        secret_fingerprint(read_connection_secret(connection))
        if connection is not None
        else None
    )
    try:
        fetch_and_save_unloaded_mcp_actions(
            integration, user, db_session, renew_token=False
        )
    except OnyxError as error:
        db_session.rollback()
        if not (
            error.error_code is OnyxErrorCode.CREDENTIAL_INVALID
            or is_server_refusal(error)
        ):
            logger.info(
                "Integration %s: no actions after the sign-in: %s",
                integration.id,
                error.detail,
            )
            return
        # A newer sign-in can have replaced the refused one meanwhile.
        connection = get_connection(
            db_session, integration.id, owner_id, for_update=True
        )
        if (
            connection is not None
            and secret_fingerprint(read_connection_secret(connection)) == checked
        ):
            delete_connection__no_commit(db_session, integration.id, owner_id)
        db_session.commit()
        name = integration.name
        detail = f"{name} refused the sign-in. " + (
            f"Fix the setup of {name}, then connect again."
            if _can_fix_sign_in(user, integration, db_session)
            else f"Ask your admin to fix the setup of {name}."
        )
        reason = server_message(error)
        if reason is not None:
            detail += f" Error from {name}: {reason}"
        raise OnyxError(error.error_code, detail) from error


def _can_fix_sign_in(user: User, integration: Integration, db_session: Session) -> bool:
    """A manager changes the sign-in settings in the Admin panel, and the
    owner of a private integration changes them in Customize."""
    return manages_integration(
        user, integration, db_session
    ) or owns_private_integration(user, integration, db_session)


def _sign_in_failed(
    integration: Integration,
    failure: TokenExchangeFailed,
    user: User,
    db_session: Session,
) -> OnyxError:
    """A failed code exchange in plain words. A refusal most often means a
    wrong OAuth client; another failure comes from the token URL."""
    can_fix = _can_fix_sign_in(user, integration, db_session)
    ask_admin = "Ask your admin to check the sign-in settings."
    if isinstance(failure, TokenExchangeRefused):
        detail = (
            "Sign-in failed. Check the client ID and client secret in the "
            "sign-in settings."
            if can_fix
            else f"Sign-in failed. {ask_admin}"
        )
    elif isinstance(failure, TokenResponseUnreadable):
        detail = (
            f"The sign-in server of {integration.name} sent an answer Onyx cannot read."
        )
        if not can_fix:
            detail += f" {ask_admin}"
    else:
        detail = f"Onyx could not reach the sign-in server of {integration.name}. " + (
            "Check the token URL." if can_fix else ask_admin
        )
    return OnyxError(OnyxErrorCode.BAD_GATEWAY, detail)


def _provider_refused(
    integration: Integration,
    oauth_error: str,
    error_description: str | None,
    user: User,
    db_session: Session,
) -> OnyxError:
    """A provider error on the callback in plain words, with the provider's
    own reason as one short line of plain text."""
    name = integration.name
    if oauth_error == "access_denied":
        detail = f"The sign-in to {name} was cancelled or denied. Try again."
    elif not _can_fix_sign_in(user, integration, db_session):
        detail = (
            f"{name} denied the sign-in. Ask your admin to check the sign-in settings."
        )
    elif oauth_error == "invalid_scope":
        detail = f"{name} denied the sign-in. Check the scopes."
    else:
        detail = f"{name} denied the sign-in. Check the sign-in settings."
    reason = plain_line(error_description or "")
    if reason is not None:
        detail += f" Error from {name}: {reason}"
    return OnyxError(
        OnyxErrorCode.INVALID_INPUT, detail, extra={"oauth_error": oauth_error}
    )


def _single_line(text: str) -> str:
    """Provider text goes to the log too, so it gets no line breaks."""
    return " ".join(text.split())[:_MAX_PROVIDER_ERROR_LENGTH]


def _check_response_issuer(
    integration: Integration, metadata: OAuthMetadata, iss: str | None
) -> None:
    """RFC 9207, before the code exchange and before provider error text."""
    try:
        validate_authorization_response_iss(iss, metadata)
    except OAuthFlowError:
        logger.warning("OAuth callback for integration %s: bad iss", integration.id)
        reason = (
            "did not name its authorization server"
            if iss is None
            else "came from a different authorization server than the one Onyx "
            "sent you to. Onyx did not use it"
        )
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"The sign-in response for {integration.name} {reason}. Try again. "
            "If this repeats, ask an admin to check the integration's OAuth "
            "settings.",
            extra={
                "oauth_error": "issuer_missing" if iss is None else "issuer_mismatch"
            },
        )


def _raise_settings_changed() -> NoReturn:
    raise OnyxError(
        OnyxErrorCode.INVALID_INPUT,
        "The sign-in settings changed while you signed in. Try again.",
    )


def _check_settings_unchanged(
    integration: Integration,
    payload: IntegrationOAuthAttemptPayload,
    db_session: Session,
) -> IntegrationOAuthClient:
    oauth_client = _oauth_client_or_raise(integration, db_session)
    if not secrets.compare_digest(
        payload.configuration_fingerprint,
        _configuration_fingerprint(
            integration, oauth_client, payload.for_organization, db_session
        ),
    ):
        _raise_settings_changed()
    return oauth_client


def _lock_and_check_settings_unchanged(
    integration_id: int,
    payload: IntegrationOAuthAttemptPayload,
    db_session: Session,
) -> None:
    """A settings change holds the integration row lock, so a grant from the
    old settings is not saved after the change commits."""
    lock_integration__no_commit(integration_id, db_session)
    integration = get_integration_by_id(integration_id, db_session)
    if integration is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "The integration no longer exists.")
    _check_settings_unchanged(integration, payload, db_session)


def _complete_manual(
    integration: Integration,
    oauth_client: IntegrationOAuthClient,
    payload: IntegrationOAuthAttemptPayload,
    owner_id: UUID | None,
    code: str,
    db_session: Session,
) -> None:
    client_id, client_secret = _client_id_and_secret(integration, oauth_client)
    authorization_url, token_url = _manual_urls(integration, oauth_client)
    # The exchange raises ValueError both for a blocked URL and for a bad
    # answer; the check here keeps the two apart.
    try:
        validate_oauth_endpoint_url(token_url, resolve_dns=False)
    except (SSRFException, ValueError) as error:
        raise TokenExchangeFailed("the token URL is not allowed") from error
    try:
        token_data = exchange_oauth_code_for_token(
            OAuthFlowParams(
                authorization_url=authorization_url,
                token_url=token_url,
                client_id=client_id,
                client_secret=client_secret,
                token_endpoint_auth_method=oauth_client.token_endpoint_auth_method,
                scopes=oauth_client.scopes,
                additional_params=oauth_client.additional_params,
            ),
            code,
            integration_oauth_redirect_uri(integration),
            code_verifier=payload.code_verifier,
        )
    except TokenEndpointError as error:
        oauth_error, _ = oauth_error_from_response(error.content, error.content_type)
        raise TokenExchangeRefused(error.status_code, oauth_error) from error
    except requests.HTTPError as error:
        if error.response is None:
            raise TokenExchangeFailed("the token request failed") from error
        oauth_error, _ = oauth_error_from_response(
            error.response.content, error.response.headers.get("content-type")
        )
        raise TokenExchangeRefused(error.response.status_code, oauth_error) from error
    except requests.exceptions.JSONDecodeError as error:
        raise TokenResponseUnreadable("the token response is not JSON") from error
    except (requests.RequestException, SSRFException) as error:
        raise TokenExchangeFailed(
            f"the token request failed ({type(error).__name__})"
        ) from error
    except ValueError as error:
        raise TokenResponseUnreadable(
            f"the token response is not valid ({error})"
        ) from error
    _lock_and_check_settings_unchanged(integration.id, payload, db_session)
    expires_at = token_data.get("expires_at")
    scope = token_data.get("scope")
    refresh_token = token_data.get("refresh_token")
    token_type = token_data.get("token_type")
    upsert_connection__no_commit(
        db_session,
        integration_id=integration.id,
        user_id=owner_id,
        secret=ConnectionSecret(
            access_token=token_data["access_token"],
            refresh_token=refresh_token if isinstance(refresh_token, str) else None,
            token_type=token_type if isinstance(token_type, str) else None,
        ).model_dump(mode="json"),
        expires_at=(
            datetime.fromtimestamp(expires_at, tz=timezone.utc)
            if isinstance(expires_at, (int, float))
            else None
        ),
        granted_scopes=parse_scopes(scope),
    )


def _complete_mcp(
    integration: Integration,
    oauth_client: IntegrationOAuthClient,
    payload: IntegrationOAuthAttemptPayload,
    owner_id: UUID | None,
    code: str,
    db_session: Session,
) -> None:
    mcp = payload.mcp
    if mcp is None or payload.code_verifier is None:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, "The sign-in attempt is not an MCP sign-in."
        )
    _, endpoint = _mcp_config_or_raise(integration, db_session)
    server = integration_mcp_server_connection(endpoint, integration, oauth_client)
    storage = IntegrationTokenStorage(
        integration.id,
        owner_id,
        load_stored_tokens=False,
        cimd_enabled=oauth_client.cimd_enabled,
        expected_client_information_fingerprint=mcp.client_information_fingerprint,
        check_settings_unchanged=lambda session: _lock_and_check_settings_unchanged(
            integration.id, payload, session
        ),
        after_authorization=(
            (
                lambda session: set_member_on__no_commit(
                    owner_id, integration, True, session
                )
            )
            if owner_id is not None
            else None
        ),
    )
    provider: OnyxOAuthClientProvider = make_integration_oauth_provider(server, storage)
    client_information = run_async_sync_no_cancel(storage.get_client_info())
    # The client must still be the client of this sign-in, so the code and a
    # client secret never go to another server's token endpoint.
    if (
        client_information is None
        or mcp_oauth_client_information_fingerprint(client_information)
        != mcp.client_information_fingerprint
    ):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "MCP OAuth client registration changed while authorization was pending.",
        )
    context = provider.context
    if oauth_client.provider_mode.discovers:
        context.protected_resource_metadata = mcp.protected_resource_metadata
        context.oauth_metadata = mcp.oauth_metadata
        context.auth_server_url = mcp.authorization_server_url
        context.protocol_version = mcp.protocol_version
    context.client_metadata.scope = mcp.scope
    context.client_metadata.redirect_uris = [mcp.redirect_uri]
    context.client_info = client_information
    run_async_sync_no_cancel(
        provider.complete_authorization_code_exchange(
            code,
            payload.code_verifier,
            resource=str(mcp.resource) if mcp.resource else None,
        )
    )
