import re
import socket
import time
from collections.abc import Callable
from functools import lru_cache
from urllib.parse import urlencode, urlsplit

from cachetools import TTLCache
from fastmcp.server.auth import OAuthProvider
from fastmcp.server.auth.auth import AccessToken
from fastmcp.server.auth.cimd import CIMDFetcher, CIMDFetchError, CIMDValidationError
from fastmcp.server.auth.ssrf import SSRFError
from mcp.server.auth.provider import (
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
)
from mcp.server.auth.settings import ClientRegistrationOptions, RevocationOptions
from mcp.shared.auth import (
    InvalidRedirectUriError,
    InvalidScopeError,
    OAuthClientInformationFull,
    OAuthToken,
)
from pydantic import AnyUrl, BaseModel, ConfigDict
from starlette.concurrency import run_in_threadpool

from onyx.auth.constants import (
    OAUTH_PROVIDER_GRANT_LIFETIME,
    OAUTH_PROVIDER_MAX_NEW_DYNAMIC_CLIENTS_PER_USER,
    OAUTH_PROVIDER_MAX_URL_LENGTH,
    OAUTH_PROVIDER_SCOPES,
    OAUTH_PROVIDER_SECRET_PATTERN,
)
from onyx.auth.oauth_provider import is_supported_oauth_provider_scope_request
from onyx.db.engine.async_sql_engine import get_async_session_context_manager
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.oauth_provider import (
    OAUTH_PROVIDER_STORAGE_ERRORS,
    OAuthProviderClientLimitError,
    create_oauth_provider_grant__no_commit,
    get_oauth_provider_client,
    get_oauth_provider_owner,
    get_oauth_provider_token_owner,
    load_oauth_provider_refresh__no_commit,
    mark_oauth_provider_client_granted,
    oauth_provider_owner_is_member,
    oauth_provider_owner_snapshot,
    record_oauth_provider_client_use,
    register_oauth_provider_client,
    resolve_oauth_provider_access_token,
    revoke_oauth_provider_token__no_commit,
    rotate_oauth_provider_refresh__no_commit,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.oauth_provider.attempts import (
    consume_authorization_code,
    get_authorization_code,
    store_authorization_request,
)
from onyx.oauth_provider.config import (
    canonical_mcp_resource,
    is_loopback_host,
    oauth_client_registration,
    oauth_url_host,
    validate_oauth_url,
)
from onyx.oauth_provider.models import (
    OAuthClientRegistration,
    OAuthProviderAuthorizationCode,
    OAuthProviderSettings,
    OAuthProviderTokenPair,
    PendingOAuthProviderAuthorization,
    StoredOAuthProviderCode,
)
from onyx.utils.audit import AuditAction, AuditActor, AuditOutcome, emit_audit_event
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

_PKCE_CHALLENGE = re.compile(OAUTH_PROVIDER_SECRET_PATTERN)
CLIENT_LIMIT_MESSAGE = (
    f"You connected {OAUTH_PROVIDER_MAX_NEW_DYNAMIC_CLIENTS_PER_USER} new apps in the"
    f" last {OAUTH_PROVIDER_GRANT_LIFETIME.days} days. Reconnect an app you already"
    " use, or try again later."
)
_HTTPS_PORT = 443
# Repeated requests for a document that failed to load reuse the failure. The
# lifetime is short, so a client recovers soon after its host does.
_METADATA_FETCH_FAILURES: TTLCache[str, bool] = TTLCache(maxsize=1024, ttl=30)
_UNSUPPORTED_SCOPE = "Only read:search, read:chat and write:chat access are supported"


def _matches_loopback_redirect(requested: AnyUrl, registered: list[AnyUrl]) -> bool:
    requested_parts = urlsplit(str(requested))
    if not is_loopback_host(requested_parts.hostname):
        return False
    for candidate in registered:
        registered_parts = urlsplit(str(candidate))
        if (
            is_loopback_host(registered_parts.hostname)
            and registered_parts.scheme == requested_parts.scheme
            and registered_parts.hostname == requested_parts.hostname
            and registered_parts.path == requested_parts.path
            and registered_parts.query == requested_parts.query
        ):
            return True
    return False


class LoopbackRedirectOAuthClient(OAuthClientInformationFull):
    # RFC 8252 7.3: a registered loopback redirect URI matches a requested URI
    # on the same host regardless of port, so `http://localhost/callback`
    # accepts `http://localhost:<ephemeral-port>/callback`.
    def validate_redirect_uri(self, redirect_uri: AnyUrl | None) -> AnyUrl:
        try:
            return super().validate_redirect_uri(redirect_uri)
        except InvalidRedirectUriError:
            if (
                redirect_uri is not None
                and self.redirect_uris is not None
                and _matches_loopback_redirect(redirect_uri, self.redirect_uris)
            ):
                return redirect_uri
            raise

    # Every grant carries all supported scopes, so a client registered before
    # a scope was added may still ask for it.
    def validate_scope(self, requested_scope: str | None) -> list[str] | None:
        if requested_scope is None:
            return None
        scopes = requested_scope.split()
        if not is_supported_oauth_provider_scope_request(scopes):
            raise InvalidScopeError(_UNSUPPORTED_SCOPE)
        return scopes


class OAuthClientMetadataUnavailable(OnyxError):
    def __init__(self) -> None:
        super().__init__(
            OnyxErrorCode.SERVICE_UNAVAILABLE, "Client metadata is unavailable"
        )


class OAuthClientMetadataFetchFailed(OAuthClientMetadataUnavailable):
    """The host in the `client_id` URL did not serve the document. The caller
    chose that host, so `/authorize` reports a client error. The token endpoint
    keeps the 503, because a client may discard its grant on `invalid_client`."""


class AuthorizationClientSnapshot(BaseModel):
    model_config = ConfigDict(frozen=True)

    client_id: str
    client: OAuthClientInformationFull | None


@lru_cache(maxsize=128)
def _cimd_fetcher(_client_id: str) -> CIMDFetcher:
    return CIMDFetcher()


def validate_public_oauth_client(client: OAuthClientInformationFull) -> None:
    if client.token_endpoint_auth_method != "none" or client.client_secret is not None:
        raise ValueError("Only public clients with PKCE are supported")
    if not client.client_id or len(client.client_id) > OAUTH_PROVIDER_MAX_URL_LENGTH:
        raise ValueError("Invalid client identifier")
    if client.client_name is not None and (
        len(client.client_name) > 256
        or any(ord(character) < 32 for character in client.client_name)
    ):
        raise ValueError("Invalid client name")
    if not client.redirect_uris or len(client.redirect_uris) > 10:
        raise ValueError("Between one and ten redirect URIs are required")
    for redirect_uri in client.redirect_uris:
        validate_oauth_url(str(redirect_uri), allow_query=True)
    # Clients may advertise grants we do not serve (Claude lists jwt-bearer);
    # the token endpoint rejects those, so only the code flow is required here.
    if (
        "authorization_code" not in client.grant_types
        or "code" not in client.response_types
    ):
        raise ValueError("The client must support the authorization code flow")
    if client.scope is not None and not is_supported_oauth_provider_scope_request(
        client.scope.split()
    ):
        raise ValueError(_UNSUPPORTED_SCOPE)


def _create_grant(
    record: StoredOAuthProviderCode, *, issue_refresh: bool
) -> OAuthProviderTokenPair | None:
    try:
        redirect_host = oauth_url_host(str(record.authorization.params.redirect_uri))
    except ValueError:
        return None
    with get_session_with_current_tenant() as session:
        owner = get_oauth_provider_owner(session, record.user_id)
    if owner is None or not oauth_provider_owner_is_member(
        get_current_tenant_id(), owner.email, owner.oauth_identities
    ):
        return None
    with get_session_with_current_tenant() as session:
        pair = create_oauth_provider_grant__no_commit(
            session,
            user_id=record.user_id,
            client_id=record.authorization.client_id,
            client_name=record.authorization.client_name,
            redirect_host=redirect_host,
            resource=record.authorization.params.resource or "",
            scopes=record.authorization.params.scopes or [],
            issue_refresh=issue_refresh,
        )
        # Commit the catalog mark first. A storage error aborts the exchange,
        # and a deleted registration gets no grant.
        if (
            pair is not None
            and oauth_client_registration(record.authorization.client_id)
            == OAuthClientRegistration.DYNAMIC_REGISTRATION
            and not mark_oauth_provider_client_granted(record.authorization.client_id)
        ):
            return None
        session.commit()
    if pair is not None:
        emit_audit_event(
            AuditAction.OAUTH_GRANT_CREATE,
            AuditOutcome.SUCCESS,
            actor=AuditActor(user_id=str(record.user_id), email=owner.email),
            resource_type="oauth_grant",
            resource_id=str(pair.grant_id),
            extra={
                "client_id": record.authorization.client_id,
                "client_name": record.authorization.client_name,
                "scopes": list(pair.scopes),
            },
        )
    return pair


def _with_authorized_refresh[T](
    operation: Callable[..., T | None], token: str, *, client_id: str, resource: str
) -> T | None:
    with get_session_with_current_tenant() as session:
        owner = get_oauth_provider_token_owner(
            session, token, client_id=client_id, resource=resource
        )
    if owner is None:
        return None
    if not oauth_provider_owner_is_member(
        get_current_tenant_id(), owner.email, owner.oauth_identities
    ):
        _revoke_token(token, client_id=client_id, resource=resource)
        return None
    with get_session_with_current_tenant() as session:
        result = operation(session, token, client_id=client_id, resource=resource)
        session.commit()
        return result


def _revoke_token(token: str, *, client_id: str, resource: str) -> None:
    with get_session_with_current_tenant() as session:
        grant = revoke_oauth_provider_token__no_commit(
            session, token, client_id=client_id, resource=resource
        )
        session.commit()
        if grant is None:
            return
        user_id = str(grant.user_id)
        grant_id = str(grant.id)
    emit_audit_event(
        AuditAction.OAUTH_GRANT_REVOKE,
        AuditOutcome.SUCCESS,
        actor=AuditActor(user_id=user_id, oauth_client_id=client_id),
        resource_type="oauth_grant",
        resource_id=grant_id,
        extra={"client_id": client_id, "source": "token_revocation"},
    )


def _record_client_use(client_id: str) -> None:
    # A CIMD client (an https:// client_id) has no registration row.
    if client_id.startswith("https://"):
        return
    try:
        record_oauth_provider_client_use(client_id)
    except OAUTH_PROVIDER_STORAGE_ERRORS:
        logger.warning("Could not record use of an OAuth provider client")


def _token_response(pair: OAuthProviderTokenPair) -> OAuthToken:
    return OAuthToken(
        access_token=pair.access_token,
        token_type="Bearer",
        expires_in=max(0, int(pair.expires_at.timestamp() - time.time())),
        refresh_token=pair.refresh_token,
        scope=" ".join(pair.scopes),
    )


class OnyxOAuthProvider(OAuthProvider):
    def __init__(
        self,
        settings: OAuthProviderSettings,
        *,
        authorization_client: AuthorizationClientSnapshot | None = None,
    ) -> None:
        super().__init__(
            base_url=settings.issuer_url,
            client_registration_options=ClientRegistrationOptions(
                enabled=True,
                valid_scopes=list(OAUTH_PROVIDER_SCOPES),
                default_scopes=list(OAUTH_PROVIDER_SCOPES),
            ),
            revocation_options=RevocationOptions(enabled=True),
        )
        self.settings = settings
        self.authorization_client = authorization_client

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        if (
            self.authorization_client is not None
            and self.authorization_client.client_id == client_id
        ):
            return self.authorization_client.client
        if len(client_id) > OAUTH_PROVIDER_MAX_URL_LENGTH:
            return None
        if (
            oauth_client_registration(client_id)
            == OAuthClientRegistration.DYNAMIC_REGISTRATION
        ):
            stored = await run_in_threadpool(get_oauth_provider_client, client_id)
            if stored is None:
                return None
            return LoopbackRedirectOAuthClient.model_validate(stored.model_dump())
        try:
            validate_oauth_url(client_id, allow_query=True)
            if urlsplit(client_id).port not in (None, _HTTPS_PORT):
                logger.warning("OAuth client metadata URL must use port 443")
                return None
            if client_id in _METADATA_FETCH_FAILURES:
                raise OAuthClientMetadataFetchFailed()
            document = await _cimd_fetcher(client_id).fetch(client_id)
            if str(document.client_id) != client_id:
                return None
            redirect_uris = [
                AnyUrl(validate_oauth_url(uri, allow_query=True))
                for uri in document.redirect_uris
            ]
            # The token endpoint only serves public PKCE clients. A client that signs
            # token requests (ChatGPT) is served as public only when no local app
            # can receive its codes on a loopback redirect.
            if document.token_endpoint_auth_method != "none" and any(
                is_loopback_host(urlsplit(str(uri)).hostname) for uri in redirect_uris
            ):
                return None
            client = LoopbackRedirectOAuthClient(
                client_id=client_id,
                client_name=document.client_name or urlsplit(client_id).netloc,
                redirect_uris=redirect_uris,
                grant_types=document.grant_types,
                response_types=document.response_types,
                scope=document.scope or " ".join(OAUTH_PROVIDER_SCOPES),
                token_endpoint_auth_method="none",
            )
            validate_public_oauth_client(client)
            return client
        except CIMDFetchError as error:
            _METADATA_FETCH_FAILURES[client_id] = True
            logger.warning(
                "Could not fetch OAuth client metadata from %s: %s",
                oauth_url_host(client_id),
                error,
            )
            raise OAuthClientMetadataFetchFailed() from None
        except CIMDValidationError as error:
            logger.warning(
                "Rejected OAuth client metadata from %s: %s",
                oauth_url_host(client_id),
                error,
            )
            cause = error.__cause__
            if (
                isinstance(cause, SSRFError)
                and isinstance(cause.__cause__, socket.gaierror)
                and cause.__cause__.errno in {socket.EAI_AGAIN, socket.EAI_FAIL}
            ):
                raise OAuthClientMetadataUnavailable() from error
            return None
        except ValueError:
            return None

    async def register_client(
        self, client_info: OAuthClientInformationFull, *, source: str | None = None
    ) -> None:
        try:
            validate_public_oauth_client(client_info)
            await run_in_threadpool(
                register_oauth_provider_client, client_info, source=source
            )
        except ValueError as error:
            raise RegistrationError("invalid_client_metadata", str(error)) from error

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        try:
            resource = canonical_mcp_resource(
                params.resource
                if params.resource is not None
                else self.settings.mcp_resource_url,
                self.settings,
            )
        except ValueError as error:
            raise AuthorizeError("invalid_request", "Invalid resource") from error
        if params.scopes and not is_supported_oauth_provider_scope_request(
            params.scopes
        ):
            raise AuthorizeError("invalid_scope", _UNSUPPORTED_SCOPE)
        if _PKCE_CHALLENGE.fullmatch(params.code_challenge) is None:
            raise AuthorizeError(
                "invalid_request", "A valid S256 PKCE challenge is required"
            )
        if not client.client_id:
            raise AuthorizeError("invalid_request", "Client identifier is required")
        normalized = params.model_copy(
            update={"resource": resource, "scopes": list(OAUTH_PROVIDER_SCOPES)}
        )
        request_id = await run_in_threadpool(
            store_authorization_request,
            PendingOAuthProviderAuthorization(
                client_id=client.client_id,
                client_name=client.client_name or "OAuth client",
                params=normalized,
            ),
        )
        return f"{self.settings.web_url}/oauth-provider/authorize?{urlencode({'request': request_id})}"

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> OAuthProviderAuthorizationCode | None:
        record = await run_in_threadpool(get_authorization_code, authorization_code)
        if (
            record is None
            or record.authorization.client_id != client.client_id
            or record.tenant_id != get_current_tenant_id()
        ):
            return None
        params = record.authorization.params
        return OAuthProviderAuthorizationCode(
            code=authorization_code,
            client_id=record.authorization.client_id,
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            scopes=params.scopes or [],
            resource=params.resource,
            expires_at=record.expires_at,
            subject=str(record.user_id),
            user_id=record.user_id,
            tenant_id=record.tenant_id,
        )

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        if not isinstance(authorization_code, OAuthProviderAuthorizationCode):
            raise TokenError("invalid_grant", "Invalid authorization code")
        record = await run_in_threadpool(
            consume_authorization_code, authorization_code.code
        )
        if (
            record is None
            or record.authorization.client_id != client.client_id
            or record.user_id != authorization_code.user_id
            or record.tenant_id != get_current_tenant_id()
            or record.authorization.params.resource != self.settings.mcp_resource_url
        ):
            raise TokenError("invalid_grant", "Invalid or expired authorization code")
        try:
            pair = await run_in_threadpool(
                _create_grant,
                record,
                issue_refresh="refresh_token" in client.grant_types,
            )
        except OAuthProviderClientLimitError as error:
            raise TokenError("invalid_grant", CLIENT_LIMIT_MESSAGE) from error
        if pair is None:
            raise TokenError("invalid_grant", "Authorization is no longer available")
        return _token_response(pair)

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        client_id = client.client_id
        if not client_id or not refresh_token:
            return None
        info = await run_in_threadpool(
            lambda: _with_authorized_refresh(
                load_oauth_provider_refresh__no_commit,
                refresh_token,
                client_id=client_id,
                resource=self.settings.mcp_resource_url,
            )
        )
        if info is None:
            return None
        return RefreshToken(
            token=refresh_token,
            client_id=info.grant.client_id,
            scopes=list(info.grant.scopes),
            expires_at=int(info.expires_at.timestamp()),
            subject=str(info.grant.user_id),
        )

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        client_id = client.client_id
        if not client_id or not is_supported_oauth_provider_scope_request(scopes):
            raise TokenError("invalid_scope", _UNSUPPORTED_SCOPE)
        pair = await run_in_threadpool(
            lambda: _with_authorized_refresh(
                rotate_oauth_provider_refresh__no_commit,
                refresh_token.token,
                client_id=client_id,
                resource=self.settings.mcp_resource_url,
            )
        )
        if pair is None:
            raise TokenError("invalid_grant", "Invalid or expired refresh token")
        await run_in_threadpool(_record_client_use, client_id)
        return _token_response(pair)

    async def load_access_token(self, token: str) -> AccessToken | None:
        if not token:
            return None
        async with get_async_session_context_manager() as session:
            result = await resolve_oauth_provider_access_token(
                session, token, resource=self.settings.mcp_resource_url
            )
        if result is None:
            return None
        user, info = result
        owner = oauth_provider_owner_snapshot(user)
        if not await run_in_threadpool(
            oauth_provider_owner_is_member,
            get_current_tenant_id(),
            owner.email,
            owner.oauth_identities,
        ):
            return None
        return AccessToken(
            token=token,
            client_id=info.grant.client_id,
            scopes=list(info.grant.scopes),
            expires_at=int(info.expires_at.timestamp()),
            resource=info.grant.resource,
            subject=str(user.id),
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        await run_in_threadpool(
            _revoke_token,
            token.token,
            client_id=token.client_id,
            resource=self.settings.mcp_resource_url,
        )
