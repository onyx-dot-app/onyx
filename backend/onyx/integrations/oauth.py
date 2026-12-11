"""The one OAuth sign-in flow for every integration. Endpoints come from the
OAuth client: the URLs an admin entered, a built-in provider, or the MCP SDK."""

import secrets
from datetime import datetime, timezone
from uuid import UUID

import requests
from mcp.client.auth import PKCEParameters
from mcp.client.auth.exceptions import OAuthFlowError
from mcp.client.auth.oauth2 import OAuthContext
from mcp.client.auth.utils import validate_authorization_response_iss
from mcp.shared.auth import OAuthMetadata
from pydantic import AnyUrl
from sqlalchemy.orm import Session

from onyx.auth.oauth_token_manager import exchange_oauth_code_for_token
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
    get_oauth_client,
    upsert_connection__no_commit,
)
from onyx.db.models import Integration, IntegrationOAuthClient, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.external_apps.oauth_exchange import exchange_preset_code
from onyx.external_apps.providers.base import OAuthExternalAppProvider, OAuthFlowSpec
from onyx.integrations.access import set_member_on__no_commit
from onyx.integrations.connection_models import (
    ConnectionSecret,
    IntegrationMCPAttempt,
    IntegrationOAuthAttemptPayload,
    IntegrationOAuthCallbackResult,
    preset_credentials_to_secret,
    read_oauth_client,
)
from onyx.integrations.connections import (
    literal_headers,
    mcp_sign_in_scopes,
    not_set_up_reason,
    oauth_client_configured,
    onyx_client_entry_of,
    preset_host_values,
    preset_provider_for,
    sign_in_host,
    sign_in_settings_for,
)
from onyx.integrations.integration_catalog import load_mcp_server_config
from onyx.integrations.models import McpEndpoint, McpServerConfig
from onyx.integrations.presets import PRESET_OAUTH_REDIRECT_URI
from onyx.integrations.service import manages_integration
from onyx.oauth.authorization_attempt import (
    AuthorizationAttemptStore,
    canonical_json_fingerprint,
    generate_authorization_state,
)
from onyx.oauth.protocol import OAuthFlowParams, build_authorization_url
from onyx.server.features.mcp.client_metadata import mcp_oauth_redirect_uri
from onyx.server.features.mcp.credentials import (
    mcp_oauth_client_information_fingerprint,
)
from onyx.server.features.mcp.models import MCPPendingOAuthAuthorization
from onyx.server.features.mcp.oauth import (
    IntegrationTokenStorage,
    MCPClientRegistrationConflict,
    OnyxOAuthClientProvider,
    integration_mcp_server_connection,
    make_integration_oauth_provider,
)
from onyx.server.features.mcp.oauth_discovery import oauth_setup_error
from onyx.server.features.mcp.oauth_flow import (
    OAuthAuthorizationRedirect,
    run_oauth_discovery,
    validate_client_metadata_authorization,
)
from onyx.utils.logger import setup_logger
from onyx.utils.threadpool_concurrency import run_async_sync_no_cancel

logger = setup_logger()

# The legacy manual OAuth redirect URI; see PRESET_OAUTH_REDIRECT_URI.
_MANUAL_REDIRECT_URI = f"{WEB_DOMAIN}/oauth-config/callback"


_MAX_PROVIDER_ERROR_LENGTH = 1024

INTEGRATION_OAUTH_ATTEMPTS = AuthorizationAttemptStore(
    cache_backend_provider=get_cache_backend,
    namespace="integration",
    payload_type=IntegrationOAuthAttemptPayload,
)


def integration_oauth_redirect_uri(
    integration: Integration, oauth_client: IntegrationOAuthClient
) -> str:
    if integration.kind is IntegrationKind.MCP:
        return mcp_oauth_redirect_uri()
    if oauth_client.provider_mode is IntegrationOAuthProviderMode.PRESET:
        return PRESET_OAUTH_REDIRECT_URI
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
    if oauth_client.provider_mode is IntegrationOAuthProviderMode.DISCOVERY:
        # The sign-in itself registers the client and stores the scopes.
        settings = settings.model_copy(update={"client_id": None, "scopes": None})
    return canonical_json_fingerprint(
        {
            "integration_id": integration.id,
            "auth_mode": integration.auth_mode.value,
            "provider_mode": oauth_client.provider_mode.value,
            "for_organization": for_organization,
            "redirect_uri": integration_oauth_redirect_uri(integration, oauth_client),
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


def _preset_setup(
    integration: Integration, oauth_client: IntegrationOAuthClient, db_session: Session
) -> tuple[OAuthExternalAppProvider, OAuthFlowSpec, str, str]:
    provider = preset_provider_for(integration, db_session)
    if provider is None:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"{integration.name} has no built-in provider.",
        )
    client_id, client_secret = _client_id_and_secret(integration, oauth_client)
    if client_secret is None:
        raise _not_set_up_error(integration)
    flow = provider.resolve_oauth_flow(preset_host_values(integration, db_session))
    return provider, flow, client_id, client_secret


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
    token_may_manage: bool = True,
) -> str:
    for_organization = _check_may_connect(
        integration, user, token_may_manage, db_session
    )
    oauth_client = _oauth_client_or_raise(integration, db_session)
    if not oauth_client_configured(integration, oauth_client):
        raise _not_set_up_error(integration)
    attempt = IntegrationOAuthAttemptPayload(
        integration_id=integration.id,
        for_organization=for_organization,
        configuration_fingerprint=_configuration_fingerprint(
            integration, oauth_client, for_organization, db_session
        ),
        return_path=return_path,
    )
    if integration.kind is IntegrationKind.MCP:
        return _start_mcp(integration, oauth_client, user, attempt, db_session)

    state = generate_authorization_state()
    redirect_uri = integration_oauth_redirect_uri(integration, oauth_client)
    if oauth_client.provider_mode is IntegrationOAuthProviderMode.PRESET:
        _, flow, client_id, _ = _preset_setup(integration, oauth_client, db_session)
        additional_params = dict(flow.extra_authorize_params)
        if flow.optional_scope:
            additional_params[flow.optional_scope_param] = flow.optional_scope
        code_verifier, code_challenge = (
            generate_pkce_pair() if flow.supports_pkce else (None, None)
        )
        authorization_url = build_authorization_url(
            authorization_url=flow.authorize_url,
            client_id=client_id,
            redirect_uri=redirect_uri,
            state=state,
            scope=flow.scope,
            scope_param=flow.scope_param,
            additional_params=additional_params,
            code_challenge=code_challenge,
        )
    else:
        client_id, _ = _client_id_and_secret(integration, oauth_client)
        code_verifier, code_challenge = (
            generate_pkce_pair() if oauth_client.pkce else (None, None)
        )
        authorization_url = _manual_authorization_url(
            integration,
            oauth_client,
            client_id,
            redirect_uri,
            state,
            code_challenge,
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

    if oauth_client.provider_mode is not IntegrationOAuthProviderMode.DISCOVERY:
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

    onyx_entry = onyx_client_entry_of(integration, oauth_client)
    integration_name = integration.name
    discovery_headers = {
        name: value
        for name, value in literal_headers(integration.header_template).items()
        if name.lower() != "authorization"
    }
    # The rest calls the servers: no transaction stays open meanwhile.
    db_session.commit()
    # One consent covers every server that is on.
    requested_scopes = mcp_sign_in_scopes(
        [endpoint.url for endpoint in config.enabled_endpoints], onyx_entry
    )

    async def discover() -> str:
        provider = make_integration_oauth_provider(
            server,
            storage(),
            authorization_request_handler=persist_attempt,
            requested_scopes=requested_scopes,
            allowed_scopes=(
                onyx_entry.onyx_client_scopes if onyx_entry is not None else None
            ),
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
    iss: str | None = None,
    error: str | None = None,
    error_description: str | None = None,
    token_may_manage: bool = True,
) -> IntegrationOAuthCallbackResult:
    """Completes a sign-in from the parameters of the authorization response.
    A provider error consumes the attempt and raises after the issuer check."""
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
    if (
        payload.mcp is not None
        and payload.mcp.oauth_metadata is not None
        and oauth_client.provider_mode is IntegrationOAuthProviderMode.DISCOVERY
    ):
        _check_response_issuer(integration, payload.mcp.oauth_metadata, iss)
    if error:
        error = _single_line(error)
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            _single_line(error_description or "")
            or f"{integration.name} did not complete the sign-in ({error}).",
            extra={"oauth_error": error},
        )
    if not code:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"{integration.name} returned no authorization code.",
        )
    owner_id = _owner_id(user, for_organization)

    if integration.kind is IntegrationKind.MCP:
        # The token storage saves the grant in a session of its own.
        _complete_mcp(integration, oauth_client, payload, owner_id, code, db_session)
    else:
        if oauth_client.provider_mode is IntegrationOAuthProviderMode.PRESET:
            _complete_preset(
                integration, oauth_client, payload, owner_id, code, db_session
            )
        else:
            _complete_manual(
                integration, oauth_client, payload, owner_id, code, db_session
            )
        if owner_id is not None:
            set_member_on__no_commit(owner_id, integration, True, db_session)
        db_session.commit()
    return IntegrationOAuthCallbackResult(
        integration_id=integration.id,
        for_organization=for_organization,
        return_path=payload.return_path,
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


def _raise_settings_changed() -> None:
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
    try:
        token_data = exchange_oauth_code_for_token(
            OAuthFlowParams(
                authorization_url=authorization_url,
                token_url=token_url,
                client_id=client_id,
                client_secret=client_secret,
                scopes=oauth_client.scopes,
                additional_params=oauth_client.additional_params,
            ),
            code,
            integration_oauth_redirect_uri(integration, oauth_client),
            code_verifier=payload.code_verifier,
        )
    except (requests.RequestException, ValueError) as error:
        logger.warning(
            "Integration OAuth token exchange failed for integration %s: %s",
            integration.id,
            type(error).__name__,
        )
        raise OnyxError(
            OnyxErrorCode.BAD_GATEWAY,
            f"{integration.name} did not complete the sign-in.",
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
        granted_scopes=scope.split() if isinstance(scope, str) and scope else None,
    )


def _complete_preset(
    integration: Integration,
    oauth_client: IntegrationOAuthClient,
    payload: IntegrationOAuthAttemptPayload,
    owner_id: UUID | None,
    code: str,
    db_session: Session,
) -> None:
    provider, flow, client_id, client_secret = _preset_setup(
        integration, oauth_client, db_session
    )
    grant = exchange_preset_code(
        provider,
        flow,
        app_name=integration.name,
        code=code,
        client_id=client_id,
        client_secret=client_secret,
        redirect_uri=integration_oauth_redirect_uri(integration, oauth_client),
        code_verifier=payload.code_verifier,
    )
    _lock_and_check_settings_unchanged(integration.id, payload, db_session)
    secret, expires_at = preset_credentials_to_secret(grant.credentials)
    upsert_connection__no_commit(
        db_session,
        integration_id=integration.id,
        user_id=owner_id,
        secret=secret.model_dump(mode="json"),
        expires_at=expires_at,
        granted_scopes=grant.granted_scopes,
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
    if oauth_client.provider_mode is IntegrationOAuthProviderMode.DISCOVERY:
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
