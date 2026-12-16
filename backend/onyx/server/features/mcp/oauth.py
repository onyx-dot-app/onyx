"""Shared MCP OAuth machinery: the SDK token storage/provider and their helpers.

Used by chat tool calls (`MCPTool.run`), the integration sign-in and the Craft
sandbox proxy: anything that authenticates against an MCP server with the
credentials of an `integration_connection` row.
"""

import json
from collections.abc import AsyncGenerator, Awaitable, Callable, Collection, Sequence
from contextlib import nullcontext
from datetime import datetime, timezone
from typing import Any, TypedDict
from urllib.parse import parse_qs, parse_qsl, urlencode, urljoin, urlparse
from uuid import UUID, uuid4

import httpx2
from mcp.client.auth import OAuthClientProvider, PKCEParameters, TokenStorage
from mcp.client.auth.exceptions import OAuthFlowError
from mcp.client.auth.oauth2 import OAuthContext
from mcp.client.auth.utils import issuers_match
from mcp.shared.auth import (
    OAuthClientInformationFull,
    OAuthClientMetadata,
    OAuthMetadata,
    OAuthToken,
)
from pydantic import AnyHttpUrl, AnyUrl, ValidationError
from sqlalchemy.orm import Session

from onyx.auth.oauth_token_manager import MAX_TOKEN_RESPONSE_BYTES
from onyx.cache.interface import CacheLockAcquisitionError
from onyx.cache.locks import async_cache_shared_lock
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    IntegrationConnectionStatus,
    IntegrationOAuthProviderMode,
    MCPOAuthProviderMode,
    OAuthTokenEndpointAuthMethod,
)
from onyx.db.integration import list_mcp_servers
from onyx.db.integration_connection import (
    get_connection,
    get_oauth_client,
    mark_connection_needs_reconnect__no_commit,
    mark_integration_connections_needs_reconnect__no_commit,
    set_oauth_client_credentials__no_commit,
    upsert_connection__no_commit,
)
from onyx.db.models import (
    Integration,
    IntegrationOAuthClient,
    MCPServer,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.connection_models import (
    OAUTH_CLIENT_INFO_KEY,
    OAUTH_METADATA_KEY,
    SIGN_IN_REJECTED_REASON,
    SIGN_IN_SERVER_CHANGED_REASON,
    ConnectionSecret,
    OAuthClientCredentials,
    access_token_fingerprint,
    connection_refresh_lock_name,
    expiry_from_expires_in,
    is_entered_client,
    parse_scopes,
    read_connection,
    read_connection_secret,
    read_oauth_client,
)
from onyx.integrations.integration_catalog import (
    catalog_entry_of,
    managed_mcp_access_denied,
    onyx_client,
    onyx_client_serves,
)
from onyx.integrations.models import McpEndpoint
from onyx.oauth.authorization_attempt import generate_authorization_state
from onyx.oauth.protocol import (
    authenticate_token_request,
    ensure_offline_access_auth_params,
)
from onyx.server.features.mcp.client import is_insufficient_scope_response
from onyx.server.features.mcp.client_metadata import (
    is_mcp_oauth_cimd_client_id,
    mcp_oauth_redirect_uri,
    validated_mcp_oauth_client_metadata_url,
)
from onyx.server.features.mcp.credentials import (
    mcp_oauth_client_information_fingerprint,
)
from onyx.server.features.mcp.models import (
    MCPPendingOAuthAuthorization,
    MCPServerConnection,
)
from onyx.server.features.mcp.ssrf import (
    ResponseBudget,
    mcp_ssrf_httpx_client_factory,
)
from onyx.utils.logger import setup_logger
from onyx.utils.url import SSRFException
from shared_configs.contextvars import ONYX_REQUEST_ID_CONTEXTVAR

logger = setup_logger()

# The refresh POST is a small JSON exchange, so bound it well under the SDK's
# SSE-sized default timeout.
_REFRESH_POST_TIMEOUT_S = 30.0
# How long a contention loser waits for the lock. It must outlast the winner's
# whole refresh (POST + a couple of quick DB writes) so the loser wakes to the
# freshly persisted token instead of timing out mid-refresh and falling back to
# a stale/None header (which 401s). No cost in the common case: acquire returns
# the instant the winner releases — this is only the cap for a slow winner.
_REFRESH_LOCK_WAIT_S = _REFRESH_POST_TIMEOUT_S + 5.0
# Lease bounds how long the holder may keep the lock; exceeds the worst-case
# refresh so it can't expire mid-refresh and let a second caller reuse the
# rotating refresh token. Redis-enforced only (see cache_shared_lock).
_REFRESH_LOCK_LEASE_S = 60.0

# Refresh slightly before the real expiry to absorb network latency and clock
# skew between us and the provider, avoiding edge-of-expiry 401s.
TOKEN_EXPIRY_BUFFER_SECONDS = 30.0


OAUTH_HTTP_TIMEOUT_SECONDS = 30.0


class MCPRefreshLogContext(TypedDict):
    mcp_server_id: int | None
    mcp_server_name: str
    connection_config_id: int | None
    transport: str
    oauth_provider_mode: str
    oauth_cimd_enabled: bool


class MCPClientRegistrationConflict(Exception):
    """Another request persisted the shared client registration first."""


def same_issuer(a: str, b: str) -> bool:
    """Whether two issuer identifiers name one server, after the URL
    normalization of the SDK model. Only for stored bindings; the callback
    compares ``iss`` exactly."""
    if issuers_match(a, b):
        return True
    try:
        return AnyHttpUrl(a) == AnyHttpUrl(b)
    except ValidationError:
        return False


class MCPEnteredClientIssuerChanged(OnyxError):
    """The authorization server changed, and an admin entered the client.
    Onyx does not replace a client that an admin entered."""

    def __init__(self) -> None:
        super().__init__(
            OnyxErrorCode.INVALID_INPUT,
            "The MCP server now uses a different authorization server. An admin "
            "must enter an OAuth client for the new server in the integration "
            "settings.",
            extra={"oauth_error": "issuer_changed"},
        )


class TokenExchangeFailed(OnyxError):
    """The authorization code exchange did not give a token: the token URL
    is blocked or does not answer, or its answer is not a token. ``cause``
    goes to the log, not to the user."""

    def __init__(self, cause: str) -> None:
        super().__init__(
            OnyxErrorCode.BAD_GATEWAY,
            "The sign-in server did not give a token.",
        )
        self.cause = cause


class TokenExchangeRefused(TokenExchangeFailed):
    """The token endpoint refused the authorization code exchange."""

    def __init__(self, token_status: int, oauth_error: str | None) -> None:
        super().__init__(f"HTTP {token_status}, OAuth error {oauth_error}")
        self.token_status = token_status
        self.oauth_error = oauth_error


class TokenResponseUnreadable(TokenExchangeFailed):
    """The token endpoint answered, but its answer is not a token."""


class MCPRefreshSuperseded(Exception):
    """The grant changed while a refresh request was in flight."""


class MCPReauthenticationRequired(OAuthFlowError):
    """A non-interactive MCP operation requires a new browser grant."""

    def __init__(self) -> None:
        super().__init__("Please reconnect to the server through Onyx.")
        self.rejected_token_fingerprint: str | None = None


class MCPInsufficientScope(MCPReauthenticationRequired):
    """The server refused the token for a missing scope (RFC 6750 403
    ``insufficient_scope``)."""

    def __init__(self, *, token_fingerprint: str | None) -> None:
        super().__init__()
        # The access token that lacked the scope.
        self.token_fingerprint = token_fingerprint


def _refresh_log_context(
    mcp_server: MCPServer | MCPServerConnection, connection_config_id: int | None
) -> MCPRefreshLogContext:
    return {
        "mcp_server_id": mcp_server.id,
        "mcp_server_name": mcp_server.name,
        "connection_config_id": connection_config_id,
        "transport": mcp_server.transport.value if mcp_server.transport else "UNKNOWN",
        "oauth_provider_mode": mcp_server.oauth_provider_mode.value,
        "oauth_cimd_enabled": mcp_server.oauth_cimd_enabled,
    }


def oauth_error_from_response(
    body: bytes, content_type: str | None
) -> tuple[str | None, str]:
    """Extract only the safe OAuth error code and body format from a response."""
    normalized_content_type = (content_type or "").split(";", 1)[0].strip().lower()
    body_format = (
        "form"
        if normalized_content_type == "application/x-www-form-urlencoded"
        else "json"
    )

    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        if body_format != "form":
            body_format = "unknown"
        form_payload = parse_qs(body.decode("utf-8", errors="replace"))
        return (form_payload.get("error", [None])[0], body_format)

    if isinstance(payload, dict):
        return (payload.get("error"), body_format)
    return None, body_format


def _response_request_hostname(response: httpx2.Response) -> str | None:
    """Return the response hostname when httpx attached the originating request."""
    try:
        return response.request.url.host
    except RuntimeError:
        return None


def _with_form_field(request: httpx2.Request, key: str, value: str) -> httpx2.Request:
    """A copy of a form-encoded request with ``key`` set to ``value``."""
    form = dict(parse_qsl(request.content.decode(), keep_blank_values=True))
    form[key] = value
    headers = {
        name: header_value
        for name, header_value in request.headers.items()
        if name.lower() != "content-length"
    }
    return httpx2.Request(request.method, request.url, data=form, headers=headers)


def oauth_token_from_response(body: bytes) -> OAuthToken:
    """Parse JSON or form-encoded OAuth token responses."""
    try:
        return OAuthToken.model_validate_json(body)
    except ValidationError as json_error:
        form_payload = parse_qs(body.decode("utf-8", errors="replace"))
        payload = {key: values[0] for key, values in form_payload.items() if values}
        try:
            return OAuthToken.model_validate(payload)
        except ValidationError:
            raise json_error from None


def _known_provider_oauth_metadata(
    mcp_server: MCPServer | MCPServerConnection,
) -> OAuthMetadata | None:
    """Expose a KNOWN_PROVIDER server's configured endpoints as SDK OAuth
    metadata so refresh targets the real token endpoint, not the SDK's
    `<server-origin>/token` fallback."""
    if (
        mcp_server.oauth_provider_mode != MCPOAuthProviderMode.KNOWN_PROVIDER
        or not mcp_server.oauth_authorization_endpoint
        or not mcp_server.oauth_token_endpoint
    ):
        return None
    parsed = urlparse(mcp_server.oauth_authorization_endpoint)
    return OAuthMetadata(
        issuer=f"{parsed.scheme}://{parsed.netloc}",
        authorization_endpoint=mcp_server.oauth_authorization_endpoint,
        token_endpoint=mcp_server.oauth_token_endpoint,
    )


AuthorizationRequestHandler = Callable[
    [MCPPendingOAuthAuthorization, OAuthContext], Awaitable[None]
]


class OAuthAuthorizationRequired(Exception):
    """Control signal for the browser boundary of a resumable OAuth flow.

    The MCP SDK currently has no resumable browser boundary, so this unwinds its
    inline HTTPX auth flow after the pending attempt has been persisted. Keep it
    as an ordinary exception so framework cancellation and error handling retain
    their normal Python semantics.
    """

    def __init__(self, authorization: MCPPendingOAuthAuthorization) -> None:
        super().__init__("MCP OAuth browser authorization is required")
        self.authorization = authorization


def _authorization_handoffs(
    error: BaseException,
) -> list[OAuthAuthorizationRequired]:
    if isinstance(error, OAuthAuthorizationRequired):
        return [error]
    if isinstance(error, BaseExceptionGroup):
        return [
            handoff
            for nested_error in error.exceptions
            for handoff in _authorization_handoffs(nested_error)
        ]
    return []


async def run_with_authorization_handoff(
    operation: Awaitable[object],
) -> MCPPendingOAuthAuthorization | None:
    """Run one SDK operation, returning its resumable browser handoff.

    AnyIO may wrap the control signal in nested exception groups. A group that
    also contains a real failure is still a failure; only a single, otherwise
    clean handoff is converted into a normal result.
    """
    try:
        await operation
    except OAuthAuthorizationRequired as error:
        return error.authorization
    except ExceptionGroup as error:
        matching_errors, unexpected_errors = error.split(OAuthAuthorizationRequired)
        if unexpected_errors is not None:
            raise unexpected_errors
        if matching_errors is None:
            raise error
        handoffs = _authorization_handoffs(matching_errors)
        if len(handoffs) != 1:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "MCP OAuth discovery produced multiple authorization redirects.",
            )
        return handoffs[0].authorization
    return None


class _IssuerIdentifier(str):
    """An authorization server from protected resource metadata. It equals an
    issuer that names the same server: Google lists
    `https://accounts.google.com/` and its metadata names the issuer
    `https://accounts.google.com`. The SDK compares the two as plain strings,
    and only a root issuer has the two forms (`issuers_match`)."""

    # The SDK passes this value to `urlsplit`, which caches by hash. A hash by
    # exact spelling keeps one cache entry for each spelling.
    __hash__ = str.__hash__

    def __eq__(self, other: object) -> bool:
        return isinstance(other, str) and issuers_match(str(self), str(other))

    def __ne__(self, other: object) -> bool:
        return not self == other


# The redirects that the token refresh after a refused token follows, as the
# MCP SDK follows them for its own auth requests.
_REFRESH_REDIRECT_LIMIT = 5


def _within_origin(url: httpx2.URL, location: httpx2.URL) -> bool:
    """Same scheme, host and port, or the https upgrade on default ports."""
    if (url.scheme, url.host, url.port) == (
        location.scheme,
        location.host,
        location.port,
    ):
        return True
    return (
        url.host == location.host
        and url.scheme == "http"
        and url.port is None
        and location.scheme == "https"
        and location.port is None
    )


def _next_request_within_origin(response: httpx2.Response) -> httpx2.Request | None:
    """The request of a redirect that keeps its method, stays within the
    origin and brings no new userinfo; else None."""
    follow = response.next_request
    if follow is None:
        return None
    sent = response.request
    if (
        follow.method != sent.method
        or (follow.url.userinfo and follow.url.userinfo != sent.url.userinfo)
        or not _within_origin(sent.url, follow.url)
    ):
        return None
    return follow


class OnyxOAuthContext(OAuthContext):
    """SDK OAuth context that authenticates a client whose registration
    names no method, such as an entered client without a stored setting.
    The SDK applies a method that the client info names."""

    def prepare_token_auth(
        self, data: dict[str, str], headers: dict[str, str] | None = None
    ) -> tuple[dict[str, str], dict[str, str]]:
        client_info = self.client_info
        if client_info is None or client_info.token_endpoint_auth_method is not None:
            return super().prepare_token_auth(data, headers)
        # The server metadata is known only at the token request: discovery
        # runs after the SDK loads the client.
        form, auth_headers = authenticate_token_request(
            data,
            configured=None,
            supported=(
                self.oauth_metadata.token_endpoint_auth_methods_supported
                if self.oauth_metadata is not None
                else None
            ),
            client_id=client_info.client_id,
            client_secret=client_info.client_secret,
        )
        return form, {**(headers or {}), **auth_headers}


class OnyxOAuthClientProvider(OAuthClientProvider):
    """MCP SDK provider with an optional resumable browser handoff.

    Without a handoff, the provider can use or refresh existing credentials but
    cannot begin interactive authorization.
    """

    def __init__(
        self,
        server_url: str,
        client_metadata: OAuthClientMetadata,
        storage: TokenStorage,
        client_metadata_url: str | None = None,
        *,
        refresh_log_context: MCPRefreshLogContext,
        authorization_request_handler: AuthorizationRequestHandler | None = None,
        authorization_state_factory: Callable[[], str] = generate_authorization_state,
        requested_scopes: Sequence[str] = (),
        allowed_scopes: Collection[str] | None = None,
    ) -> None:
        super().__init__(
            server_url=server_url,
            client_metadata=client_metadata,
            storage=storage,
            redirect_handler=None,
            callback_handler=None,
            client_metadata_url=client_metadata_url,
        )
        self.context = OnyxOAuthContext(**vars(self.context))
        # A browser sign-in asks for these scopes too, next to the ones that
        # the SDK selects from the server, and only for the allowed ones.
        self.requested_scopes = requested_scopes
        self.allowed_scopes = allowed_scopes
        self.refresh_log_context = refresh_log_context
        self.authorization_request_handler = authorization_request_handler
        self.authorization_state_factory = authorization_state_factory
        self.refresh_attempt_id: str | None = None
        self.token_expiry_before_refresh: float | None = None
        # The refresh token the in-flight refresh attempt redeemed; guards the
        # invalid_grant discard against wiping a concurrently stored grant.
        self.redeemed_refresh_token: str | None = None

    async def async_auth_flow(
        self, request: httpx2.Request
    ) -> AsyncGenerator[httpx2.Request, httpx2.Response]:
        """Single-flight the refresh, then delegate to the SDK flow.

        The SDK serializes refreshes with a per-instance context lock, but every
        tool call builds its own provider — so concurrent calls each refresh on
        their own and providers that rotate refresh tokens (Snowflake, GitHub)
        reject the second redemption with invalid_grant, which can discard the
        grant entirely. Refresh here under the cross-process cache lock first;
        the SDK flow below then sees a valid token and skips its own refresh.
        When the server refuses the access token before its stored expiry,
        redeem the refresh token once and send the request again before the
        SDK asks for a new sign-in.
        """
        storage = self.context.storage
        refresh_lock_name = (
            storage.refresh_lock_name
            if isinstance(storage, IntegrationTokenStorage)
            else None
        )
        if refresh_lock_name is not None:
            await self._initialize()
            if not self.context.is_token_valid() and self.context.can_refresh_token():
                try:
                    async with async_cache_shared_lock(
                        refresh_lock_name,
                        max_time_lock_held_s=_REFRESH_LOCK_LEASE_S,
                        wait_for_lock_s=_REFRESH_LOCK_WAIT_S,
                        logger=logger,
                    ):
                        # The lock holder may have already refreshed; re-read
                        # the stored grant before redeeming the refresh token.
                        await self._initialize()
                        if (
                            not self.context.is_token_valid()
                            and self.context.can_refresh_token()
                        ):
                            refresh_request = await self._refresh_token()
                            refresh_response = yield refresh_request
                            await self._handle_refresh_response(refresh_response)
                except CacheLockAcquisitionError:
                    # Contention outlasted the wait; the SDK flow below retries
                    # its own refresh, no worse than the unlocked status quo.
                    logger.info(
                        "mcp_token_refresh.lock_contended lock=%s", refresh_lock_name
                    )

        rejected_token_fingerprint: str | None = None
        refreshed_after_rejection = False
        while True:
            sdk_flow = super().async_auth_flow(request)
            try:
                pending = await sdk_flow.__anext__()
                while True:
                    self._check_entered_client_kept()
                    response = yield pending
                    if pending is request and response.status_code == 401:
                        rejected_token_fingerprint = (
                            self._sent_token_fingerprint(request)
                            or rejected_token_fingerprint
                        )
                        # A provider can refuse an access token before its
                        # stored expiry. A refresh token that still works
                        # saves the user a new sign-in, so try it once
                        # before the SDK starts one.
                        if (
                            not refreshed_after_rejection
                            and rejected_token_fingerprint is not None
                            and self.context.can_refresh_token()
                        ):
                            break
                    if pending is request and is_insufficient_scope_response(response):
                        # Only the user can grant the scope, so the call stops
                        # here instead of the SDK's step-up flow.
                        raise MCPInsufficientScope(
                            token_fingerprint=self._sent_token_fingerprint(request)
                        )
                    try:
                        pending = await sdk_flow.asend(response)
                    except StopAsyncIteration:
                        return
            except MCPReauthenticationRequired as error:
                error.rejected_token_fingerprint = rejected_token_fingerprint
                raise
            finally:
                await sdk_flow.aclose()
            refreshed_after_rejection = True
            # The retry sends the token that the refresh stores, or none.
            request.headers.pop("Authorization", None)
            try:
                async with (
                    async_cache_shared_lock(
                        refresh_lock_name,
                        max_time_lock_held_s=_REFRESH_LOCK_LEASE_S,
                        wait_for_lock_s=_REFRESH_LOCK_WAIT_S,
                        logger=logger,
                    )
                    if refresh_lock_name is not None
                    else nullcontext()
                ):
                    # Another call may have refreshed while this one waited.
                    await self._initialize()
                    if (
                        self._stored_token_fingerprint() == rejected_token_fingerprint
                        and self.context.can_refresh_token()
                    ):
                        refresh_response = yield await self._refresh_token()
                        # The SDK's own requests follow a redirect within
                        # the origin of the token URL; this one must too.
                        for _ in range(_REFRESH_REDIRECT_LIMIT):
                            follow = _next_request_within_origin(refresh_response)
                            if follow is None:
                                break
                            refresh_response = yield follow
                        await self._handle_refresh_response(refresh_response)
            except CacheLockAcquisitionError:
                logger.info(
                    "mcp_token_refresh.lock_contended lock=%s", refresh_lock_name
                )
                await self._initialize()

    def _stored_token_fingerprint(self) -> str | None:
        tokens = self.context.current_tokens
        if tokens is None or not tokens.access_token:
            return None
        return access_token_fingerprint(tokens.access_token)

    def _check_entered_client_kept(self) -> None:
        """The SDK drops a client bound to another issuer and registers a new
        one. Stop before that registration when an admin entered the client."""
        storage = self.context.storage
        if (
            isinstance(storage, IntegrationTokenStorage)
            and storage.entered_client_loaded
            and self.context.client_info is None
        ):
            raise MCPEnteredClientIssuerChanged()

    def _select_authorization_server(self, advertised: list[str]) -> str:
        return _IssuerIdentifier(super()._select_authorization_server(advertised))

    def _sent_token_fingerprint(self, request: httpx2.Request) -> str | None:
        """The fingerprint of the stored access token, when the request sent it."""
        tokens = self.context.current_tokens
        if (
            tokens is None
            or not tokens.access_token
            or request.headers.get("Authorization") != f"Bearer {tokens.access_token}"
        ):
            return None
        return access_token_fingerprint(tokens.access_token)

    def build_resumable_authorization_request(
        self,
    ) -> MCPPendingOAuthAuthorization:
        """Build the browser request whose continuation can run in a later task."""
        redirect_uris = self.context.client_metadata.redirect_uris
        if not redirect_uris:
            raise OAuthFlowError(
                "No redirect URIs provided for authorization code grant"
            )
        client_info = self.context.client_info
        if client_info is None or not client_info.client_id:
            raise OAuthFlowError("No client info available for authorization")

        oauth_metadata = self.context.oauth_metadata
        authorization_endpoint = (
            str(oauth_metadata.authorization_endpoint)
            if oauth_metadata and oauth_metadata.authorization_endpoint
            else urljoin(
                self.context.get_authorization_base_url(self.context.server_url),
                "/authorize",
            )
        )
        pkce = PKCEParameters.generate()
        state = self.authorization_state_factory()
        authorization_params = {
            "response_type": "code",
            "client_id": client_info.client_id,
            "redirect_uri": str(redirect_uris[0]),
            "state": state,
            "code_challenge": pkce.code_challenge,
            "code_challenge_method": "S256",
        }
        if self.context.should_include_resource_param(self.context.protocol_version):
            authorization_params["resource"] = self.context.get_resource_url()
        scopes = [
            scope
            for scope in dict.fromkeys(
                [
                    *(self.context.client_metadata.scope or "").split(),
                    *self.requested_scopes,
                ]
            )
            if self.allowed_scopes is None or scope in self.allowed_scopes
        ]
        self.context.client_metadata.scope = " ".join(scopes) or None
        if self.context.client_metadata.scope:
            authorization_params["scope"] = self.context.client_metadata.scope

        separator = "&" if "?" in authorization_endpoint else "?"
        authorization_url = ensure_offline_access_auth_params(
            f"{authorization_endpoint}{separator}{urlencode(authorization_params)}"
        )
        return MCPPendingOAuthAuthorization(
            authorization_url=authorization_url,
            state=state,
            code_verifier=pkce.code_verifier,
        )

    async def _perform_authorization_code_grant(self) -> tuple[str, str]:
        """Pause the SDK flow at the browser boundary for web applications.

        The upstream provider keeps PKCE and state in stack-local variables while
        awaiting its callback handler. In resumable mode we persist those values
        and unwind the HTTPX auth generator so the callback can run independently.
        """
        handler = self.authorization_request_handler
        if handler is None:
            raise MCPReauthenticationRequired()

        authorization = self.build_resumable_authorization_request()
        await handler(authorization, self.context)
        raise OAuthAuthorizationRequired(authorization)

    async def complete_authorization_code_exchange(
        self,
        authorization_code: str,
        code_verifier: str,
        *,
        resource: str | None = None,
    ) -> OAuthToken:
        """Exchange a callback code using a reconstructed SDK OAuth context."""
        redirect_uris = self.context.client_metadata.redirect_uris
        client_info = self.context.client_info
        if not redirect_uris or client_info is None or not client_info.client_id:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "MCP OAuth flow is missing client registration information.",
            )

        token_request = await self._exchange_token_authorization_code(
            authorization_code, code_verifier
        )
        if resource:
            # The token request names the resource the authorization request named.
            token_request = _with_form_field(token_request, "resource", resource)

        try:
            async with ResponseBudget(MAX_TOKEN_RESPONSE_BYTES).attach(
                mcp_ssrf_httpx_client_factory(
                    timeout=httpx2.Timeout(OAUTH_HTTP_TIMEOUT_SECONDS)
                )
            ) as client:
                response = await client.send(token_request)
                await response.aread()
        except (SSRFException, ValueError) as error:
            raise TokenExchangeFailed("the token URL is not allowed") from error
        except httpx2.HTTPError as error:
            raise TokenExchangeFailed(
                f"the token request failed ({type(error).__name__})"
            ) from error

        if response.status_code != 200:
            body = await response.aread()
            oauth_error, _ = oauth_error_from_response(
                body, response.headers.get("content-type")
            )
            raise TokenExchangeRefused(response.status_code, oauth_error)

        body = await response.aread()
        try:
            tokens = oauth_token_from_response(body)
        except ValidationError:
            raise TokenResponseUnreadable("the token response is not valid") from None
        if tokens.scope is None:
            # RFC 6749 5.1: a response with no scope grants the requested one.
            tokens = tokens.model_copy(
                update={"scope": self.context.client_metadata.scope}
            )
        self.context.current_tokens = tokens
        self.context.update_token_expiry(tokens)
        storage = self.context.storage
        if isinstance(storage, IntegrationTokenStorage):
            await storage.set_authorization_result(tokens, client_info)
        else:
            await storage.set_tokens(tokens)
        return tokens

    async def build_refresh_request(
        self, tokens: OAuthToken | None = None
    ) -> httpx2.Request | None:
        await self._initialize()
        if tokens is not None:
            self.context.current_tokens = tokens
        if not self.context.can_refresh_token():
            return None
        return await self._refresh_token()

    def _refresh_log_fields(self, **fields: Any) -> dict[str, Any]:
        log_fields: dict[str, Any] = {
            **self.refresh_log_context,
            "request_id": ONYX_REQUEST_ID_CONTEXTVAR.get(),
            "refresh_attempt_id": self.refresh_attempt_id,
        }
        log_fields.update(fields)
        return log_fields

    async def _refresh_token(self) -> httpx2.Request:
        self.refresh_attempt_id = uuid4().hex
        self.token_expiry_before_refresh = self.context.token_expiry_time
        current_tokens = self.context.current_tokens
        self.redeemed_refresh_token = (
            current_tokens.refresh_token if current_tokens else None
        )

        request = await super()._refresh_token()
        logger.info(
            "mcp_oauth.refresh.started",
            extra=self._refresh_log_fields(
                token_expires_at_before_refresh=self.token_expiry_before_refresh,
                token_endpoint_hostname=request.url.host,
                access_token_present=bool(
                    self.context.current_tokens
                    and self.context.current_tokens.access_token
                ),
                refresh_token_present=bool(
                    self.context.current_tokens
                    and self.context.current_tokens.refresh_token
                ),
            ),
        )
        return request

    async def _persist_refresh_tokens(self, tokens: OAuthToken) -> bool:
        storage = self.context.storage
        if not isinstance(storage, IntegrationTokenStorage):
            await storage.set_tokens(tokens)
            return True

        storage.refresh_attempt_id = self.refresh_attempt_id
        try:
            return await storage.set_refreshed_tokens(
                tokens,
                self.redeemed_refresh_token,
            )
        finally:
            storage.refresh_attempt_id = None

    async def _handle_refresh_response(self, response: httpx2.Response) -> bool:
        """Handle JSON and form-encoded refresh responses without logging secrets."""
        body = await response.aread()
        content_type = response.headers.get("content-type")
        oauth_error, body_format = oauth_error_from_response(body, content_type)
        token_endpoint_hostname = _response_request_hostname(response)

        response_fields = self._refresh_log_fields(
            http_status=response.status_code,
            response_content_type=content_type,
            response_body_format=body_format,
            oauth_error=oauth_error,
            token_endpoint_hostname=token_endpoint_hostname,
        )

        if response.status_code != 200:
            logger.warning("mcp_oauth.refresh.failed", extra=response_fields)
            self.context.clear_tokens()
            # invalid_grant means the refresh token itself is expired or
            # revoked (RFC 6749) — discard the dead grant so the connection
            # reads as unauthenticated instead of retrying forever.
            storage = self.context.storage
            if oauth_error == "invalid_grant" and isinstance(
                storage, IntegrationTokenStorage
            ):
                if await storage.discard_persisted_tokens(self.redeemed_refresh_token):
                    logger.warning("mcp_oauth.tokens_discarded", extra=response_fields)
                else:
                    logger.info(
                        "mcp_oauth.tokens_discard_skipped_stale", extra=response_fields
                    )
            return False

        try:
            token_response = oauth_token_from_response(body)
        except ValidationError:
            logger.warning("mcp_oauth.refresh.invalid_response", extra=response_fields)
            self.context.clear_tokens()
            return False

        self.context.current_tokens = token_response
        self.context.update_token_expiry(token_response)
        if not await self._persist_refresh_tokens(token_response):
            storage = self.context.storage
            current_tokens = await storage.get_tokens()
            if current_tokens is None:
                raise MCPRefreshSuperseded
            self.context.current_tokens = current_tokens
            logger.info(
                "mcp_oauth.refresh.superseded",
                extra=self._refresh_log_fields(
                    token_endpoint_hostname=token_endpoint_hostname,
                ),
            )
            return True
        logger.info(
            "mcp_oauth.refresh.succeeded",
            extra=self._refresh_log_fields(
                http_status=response.status_code,
                response_content_type=content_type,
                response_body_format=body_format,
                token_endpoint_hostname=token_endpoint_hostname,
            ),
        )
        return True


def mcp_oauth_client_metadata(
    server_name: str, scopes: Collection[str]
) -> OAuthClientMetadata:
    """What Onyx registers with an MCP server's authorization server."""
    return OAuthClientMetadata(
        client_name=f"Onyx - {server_name}",
        redirect_uris=[AnyUrl(mcp_oauth_redirect_uri())],
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
        scope=" ".join(scopes) or None,
        token_endpoint_auth_method="none",
        # Onyx is a web app with an https callback. The SDK default, native,
        # makes OIDC servers that check native redirects refuse the callback.
        application_type="web",
    )


def make_oauth_provider_with_storage(
    mcp_server: MCPServerConnection,
    storage: TokenStorage,
    *,
    connection_config_id: int | None = None,
    authorization_request_handler: AuthorizationRequestHandler | None = None,
    authorization_state_factory: Callable[[], str] = generate_authorization_state,
    requested_scopes: Sequence[str] = (),
    allowed_scopes: Collection[str] | None = None,
) -> OnyxOAuthClientProvider:
    """Build the shared provider for persisted or pending connections."""
    client_metadata_url = (
        validated_mcp_oauth_client_metadata_url()
        if mcp_server.oauth_provider_mode is MCPOAuthProviderMode.AUTO_DISCOVERY
        and mcp_server.oauth_cimd_enabled
        else None
    )
    provider = OnyxOAuthClientProvider(
        refresh_log_context=_refresh_log_context(mcp_server, connection_config_id),
        server_url=mcp_server.server_url,
        client_metadata=mcp_oauth_client_metadata(
            mcp_server.name, mcp_server.oauth_scopes
        ),
        storage=storage,
        client_metadata_url=client_metadata_url,
        authorization_request_handler=authorization_request_handler,
        authorization_state_factory=authorization_state_factory,
        requested_scopes=requested_scopes,
        allowed_scopes=allowed_scopes,
    )

    known_metadata = _known_provider_oauth_metadata(mcp_server)
    if known_metadata is not None:
        provider.context.oauth_metadata = known_metadata
    return provider


def oauth_token_from_secret(
    secret: ConnectionSecret, granted_scopes: list[str] | None
) -> OAuthToken | None:
    if not secret.access_token:
        return None
    return OAuthToken(
        access_token=secret.access_token,
        token_type="Bearer",
        refresh_token=secret.refresh_token,
        scope=" ".join(granted_scopes) if granted_scopes else None,
    )


def _secret_from_oauth_token(
    tokens: OAuthToken, previous: ConnectionSecret | None, *, keep_refresh: bool
) -> ConnectionSecret:
    refresh_token = tokens.refresh_token
    if refresh_token is None and keep_refresh and previous is not None:
        refresh_token = previous.refresh_token
    return ConnectionSecret(
        access_token=tokens.access_token,
        refresh_token=refresh_token,
        token_type=tokens.token_type,
        fields=previous.fields if previous is not None else {},
        headers=previous.headers if previous is not None else {},
    )


class IntegrationTokenStorage(TokenStorage):
    """MCP SDK storage over the integration tables: the grant lives in the
    ``integration_connection`` row of one user (or of the organization when
    ``user_id`` is None), and the client registration and discovered
    metadata live in ``integration_oauth_client``."""

    def __init__(
        self,
        integration_id: int,
        user_id: UUID | None,
        *,
        load_stored_tokens: bool = True,
        cimd_enabled: bool = True,
        expected_client_information_fingerprint: str | None = None,
        check_settings_unchanged: Callable[[Session], None] | None = None,
        check_destination: Callable[[Session], None] | None = None,
        replace_client_on_issuer_change: bool = False,
        after_authorization: Callable[[Session], None] | None = None,
    ) -> None:
        self.integration_id = integration_id
        self.user_id = user_id
        self.load_stored_tokens = load_stored_tokens
        self.cimd_enabled = cimd_enabled
        self.expected_client_information_fingerprint = (
            expected_client_information_fingerprint
        )
        self.check_settings_unchanged = check_settings_unchanged
        # Runs after each stored-token read and raises when the token is not
        # for the endpoint of the call.
        self.check_destination = check_destination
        # Only a sign-in start replaces the client of an old issuer. A tool
        # call must not reset every connection on its own.
        self.replace_client_on_issuer_change = replace_client_on_issuer_change
        # get_client_info gave the SDK a client that an admin entered.
        self.entered_client_loaded = False
        # The client that get_client_info gave the SDK, to find a change by
        # another flow before set_client_info writes.
        self._client_loaded = False
        self._loaded_client: OAuthClientInformationFull | None = None
        # Runs in the transaction that saves a new grant, so the work that
        # goes with the sign-in commits with it, or not at all.
        self.after_authorization = after_authorization
        self.refresh_attempt_id: str | None = None
        self._oauth_context: OAuthContext | None = None

    @property
    def refresh_lock_name(self) -> str:
        return connection_refresh_lock_name(self.integration_id, self.user_id)

    def bind_oauth_context(self, context: OAuthContext) -> None:
        self._oauth_context = context

    def _credentials(self, db_session: Session) -> OAuthClientCredentials:
        """The stored client, or Onyx's own client where the admin picked it
        (the onyx provider mode). Onyx's client comes from the deployment at
        each use, and goes only to the servers of its catalog entry, also when
        a server changed since its last check."""
        oauth_client = get_oauth_client(db_session, self.integration_id)
        if oauth_client is None:
            return OAuthClientCredentials()
        credentials = read_oauth_client(oauth_client)
        if oauth_client.provider_mode is not IntegrationOAuthProviderMode.ONYX:
            return credentials
        servers = list_mcp_servers(self.integration_id, db_session)
        entry = catalog_entry_of(server.server_url for server in servers)
        onyx = onyx_client(entry) if entry is not None else None
        if (
            entry is None
            or onyx is None
            or not onyx_client_serves(
                entry, [server.server_url for server in servers if server.enabled]
            )
        ):
            return credentials
        return credentials.model_copy(
            update={"client_id": onyx[0], "client_secret": onyx[1]}
        )

    async def get_tokens(self) -> OAuthToken | None:
        with get_session_with_current_tenant() as db_session:
            connection = get_connection(db_session, self.integration_id, self.user_id)
            record = read_connection(connection) if connection is not None else None
            if self._oauth_context is not None:
                self._oauth_context.token_expiry_time = (
                    record.expires_at.timestamp() - TOKEN_EXPIRY_BUFFER_SECONDS
                    if record is not None and record.expires_at is not None
                    else None
                )
                if self._oauth_context.oauth_metadata is None:
                    metadata_raw = self._credentials(db_session).registration.get(
                        OAUTH_METADATA_KEY
                    )
                    if metadata_raw:
                        self._oauth_context.oauth_metadata = (
                            OAuthMetadata.model_validate(metadata_raw)
                        )
            if (
                record is None
                or not self.load_stored_tokens
                or record.status is IntegrationConnectionStatus.NEEDS_RECONNECT
            ):
                return None
            if record.secret.broker_grant_id is not None or managed_mcp_access_denied(
                self.integration_id, db_session
            ):
                raise MCPReauthenticationRequired()
            if self.check_destination is not None:
                self.check_destination(db_session)
            return oauth_token_from_secret(record.secret, record.granted_scopes)

    async def set_tokens(self, tokens: OAuthToken) -> None:
        await self._persist_tokens(tokens, keep_refresh=True)

    async def set_refreshed_tokens(
        self, tokens: OAuthToken, redeemed_refresh_token: str | None
    ) -> bool:
        if redeemed_refresh_token is None:
            return False
        return await self._persist_tokens(
            tokens, keep_refresh=True, expected_refresh_token=redeemed_refresh_token
        )

    async def set_authorization_result(
        self, tokens: OAuthToken, client_information: OAuthClientInformationFull
    ) -> None:
        expected = (
            self.expected_client_information_fingerprint
            or mcp_oauth_client_information_fingerprint(client_information)
        )
        with get_session_with_current_tenant() as db_session:
            if self.check_settings_unchanged is not None:
                self.check_settings_unchanged(db_session)
            # The lock keeps the client from changing between the check and
            # the write of the grant.
            get_oauth_client(db_session, self.integration_id, for_update=True)
            # An entered client has no registration document, so compare the
            # client that the storage gives to the SDK.
            stored = self._client_information(db_session)
            if (
                mcp_oauth_client_information_fingerprint(client_information) != expected
                or stored is None
                or mcp_oauth_client_information_fingerprint(stored) != expected
            ):
                raise OnyxError(
                    OnyxErrorCode.INVALID_INPUT,
                    "MCP OAuth client registration changed while authorization "
                    "was pending.",
                )
            if self.after_authorization is not None:
                self.after_authorization(db_session)
            # Commits the work of after_authorization with the grant.
            self._write_tokens(db_session, tokens, keep_refresh=False)

    async def _persist_tokens(
        self,
        tokens: OAuthToken,
        *,
        keep_refresh: bool,
        expected_refresh_token: str | None = None,
    ) -> bool:
        with get_session_with_current_tenant() as db_session:
            return self._write_tokens(
                db_session,
                tokens,
                keep_refresh=keep_refresh,
                expected_refresh_token=expected_refresh_token,
            )

    def _write_tokens(
        self,
        db_session: Session,
        tokens: OAuthToken,
        *,
        keep_refresh: bool,
        expected_refresh_token: str | None = None,
    ) -> bool:
        # Lock the OAuth client before the connection, in the same order as
        # set_authorization_result, so the two paths cannot deadlock.
        metadata_client = self._lock_client_for_new_metadata(db_session)
        existing = get_connection(
            db_session, self.integration_id, self.user_id, for_update=True
        )
        record = read_connection(existing) if existing is not None else None
        previous = record.secret if record is not None else None
        if (
            keep_refresh
            and previous is not None
            and previous.broker_grant_id is not None
        ):
            raise MCPReauthenticationRequired()
        if expected_refresh_token is not None and (
            record is None
            or record.status is not IntegrationConnectionStatus.CONNECTED
            or record.secret.refresh_token != expected_refresh_token
        ):
            return False
        secret = _secret_from_oauth_token(tokens, previous, keep_refresh=keep_refresh)
        upsert_connection__no_commit(
            db_session,
            integration_id=self.integration_id,
            user_id=self.user_id,
            secret=secret.model_dump(mode="json"),
            expires_at=expiry_from_expires_in(
                tokens.expires_in, datetime.now(timezone.utc)
            ),
            granted_scopes=(
                parse_scopes(tokens.scope)
                if tokens.scope
                else (
                    record.granted_scopes
                    if keep_refresh and record is not None
                    else None
                )
            ),
        )
        if metadata_client is not None:
            oauth_client, metadata = metadata_client
            credentials = read_oauth_client(oauth_client)
            set_oauth_client_credentials__no_commit(
                db_session,
                oauth_client,
                client_id=credentials.client_id,
                client_secret=credentials.client_secret,
                registration={
                    **credentials.registration,
                    OAUTH_METADATA_KEY: metadata,
                },
            )
        db_session.commit()
        return True

    def _lock_client_for_new_metadata(
        self, db_session: Session
    ) -> tuple[IntegrationOAuthClient, dict[str, Any]] | None:
        """Returns the locked OAuth client and the discovered metadata when
        the client needs a write of that metadata."""
        if self._oauth_context is None or self._oauth_context.oauth_metadata is None:
            return None
        metadata = self._oauth_context.oauth_metadata.model_dump(mode="json")
        oauth_client = get_oauth_client(db_session, self.integration_id)
        if oauth_client is None or (
            oauth_client.legacy_format is None
            and read_oauth_client(oauth_client).registration.get(OAUTH_METADATA_KEY)
            == metadata
        ):
            return None
        oauth_client = get_oauth_client(
            db_session, self.integration_id, for_update=True
        )
        return None if oauth_client is None else (oauth_client, metadata)

    async def discard_persisted_tokens(
        self, redeemed_refresh_token: str | None
    ) -> bool:
        """A dead grant keeps its row and reads as Needs reconnect."""
        with get_session_with_current_tenant() as db_session:
            connection = get_connection(
                db_session, self.integration_id, self.user_id, for_update=True
            )
            if (
                connection is None
                or redeemed_refresh_token is None
                or read_connection_secret(connection).refresh_token
                != redeemed_refresh_token
            ):
                return False
            mark_connection_needs_reconnect__no_commit(
                db_session, connection, SIGN_IN_REJECTED_REASON
            )
            db_session.commit()
            return True

    def _client_information(
        self, db_session: Session
    ) -> OAuthClientInformationFull | None:
        oauth_client = get_oauth_client(db_session, self.integration_id)
        if oauth_client is None:
            return None
        return self._client_information_of(oauth_client, self._credentials(db_session))

    def _client_information_of(
        self, oauth_client: IntegrationOAuthClient, credentials: OAuthClientCredentials
    ) -> OAuthClientInformationFull | None:
        client_info = self._stored_client_information(
            credentials,
            oauth_client.provider_mode,
            oauth_client.token_endpoint_auth_method,
        )
        if (
            client_info is None
            or client_info.issuer is not None
            or not oauth_client.provider_mode.discovers
            or is_mcp_oauth_cimd_client_id(client_info.client_id)
        ):
            return client_info
        # A registration from before issuer binding, or an entered client,
        # belongs to the server whose metadata the last sign-in stored. The
        # binding makes the SDK drop it when the server changes.
        return client_info.model_copy(
            update={"issuer": _stored_metadata_issuer(credentials)}
        )

    def _stored_client_information(
        self,
        credentials: OAuthClientCredentials,
        provider_mode: IntegrationOAuthProviderMode,
        configured_auth_method: OAuthTokenEndpointAuthMethod | None,
    ) -> OAuthClientInformationFull | None:
        stored_raw = credentials.registration.get(OAUTH_CLIENT_INFO_KEY)
        if not is_entered_client(credentials, provider_mode):
            if not stored_raw:
                return None
            client_info = OAuthClientInformationFull.model_validate(stored_raw)
            if not self.cimd_enabled and is_mcp_oauth_cimd_client_id(
                client_info.client_id
            ):
                return None
            return client_info
        client_id = credentials.client_id
        if not client_id:
            return None
        client_secret = credentials.client_secret
        return OAuthClientInformationFull(
            client_id=client_id,
            client_secret=client_secret,
            redirect_uris=[AnyUrl(mcp_oauth_redirect_uri())],
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
            # No server registered this client. Without the admin's choice,
            # OnyxOAuthContext picks the method from the server metadata.
            token_endpoint_auth_method=(
                (configured_auth_method.value if configured_auth_method else None)
                if client_secret
                else "none"
            ),
        )

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        with get_session_with_current_tenant() as db_session:
            oauth_client = get_oauth_client(db_session, self.integration_id)
            if oauth_client is None:
                return None
            credentials = self._credentials(db_session)
            self.entered_client_loaded = is_entered_client(
                credentials, oauth_client.provider_mode
            )
            client_info = self._client_information_of(oauth_client, credentials)
            self._client_loaded = True
            self._loaded_client = client_info
            return client_info

    async def set_client_info(  # ty: ignore[invalid-method-override]
        self, info: OAuthClientInformationFull
    ) -> None:
        """Stores a new registration. The SDK registers again only when no
        client is stored or the stored client belongs to another issuer."""
        with get_session_with_current_tenant() as db_session:
            if self.check_settings_unchanged is not None:
                self.check_settings_unchanged(db_session)
            oauth_client = get_oauth_client(
                db_session, self.integration_id, for_update=True
            )
            if oauth_client is None:
                raise OnyxError(
                    OnyxErrorCode.NOT_FOUND, "The integration has no OAuth client."
                )
            # Onyx's own client counts as entered: a registration never
            # replaces it, and it is never stored.
            credentials = self._credentials(db_session)
            registration = dict(credentials.registration)
            existing = self._client_information_of(oauth_client, credentials)
            if self._client_loaded and existing != self._loaded_client:
                # Another flow changed the client after this flow read it.
                # Retry from the current client, not from a stale one.
                raise MCPClientRegistrationConflict(
                    "The MCP client registration changed during discovery"
                )
            if existing is not None and existing != info:
                if is_entered_client(credentials, oauth_client.provider_mode):
                    raise MCPEnteredClientIssuerChanged()
                # A concurrent registration found the same server. An
                # unstamped new client after a stamped one means the SDK
                # dropped the old client for another server.
                if (
                    existing.issuer is None
                    or (
                        info.issuer is not None
                        and same_issuer(existing.issuer, info.issuer)
                    )
                    or not self.replace_client_on_issuer_change
                ):
                    raise MCPClientRegistrationConflict(
                        "Concurrent MCP client registration selected a different client"
                    )
                # The grants of the old server do not work with the new
                # client, so every connection must sign in again.
                logger.info(
                    "MCP authorization server changed for integration %s; "
                    "replacing the client registration",
                    self.integration_id,
                )
                mark_integration_connections_needs_reconnect__no_commit(
                    db_session, self.integration_id, SIGN_IN_SERVER_CHANGED_REASON
                )
                registration.pop(OAUTH_METADATA_KEY, None)
            registration[OAUTH_CLIENT_INFO_KEY] = info.model_dump(mode="json")
            set_oauth_client_credentials__no_commit(
                db_session,
                oauth_client,
                client_id=info.client_id,
                client_secret=info.client_secret,
                registration=registration,
            )
            db_session.commit()


def _stored_metadata_issuer(credentials: OAuthClientCredentials) -> str | None:
    metadata = credentials.registration.get(OAUTH_METADATA_KEY)
    issuer = metadata.get("issuer") if isinstance(metadata, dict) else None
    return issuer if isinstance(issuer, str) else None


def integration_mcp_server_connection(
    endpoint: McpEndpoint,
    integration: Integration,
    oauth_client: IntegrationOAuthClient,
) -> MCPServerConnection:
    """The server settings for the SDK, with the sign-in settings read from
    the integration tables."""
    return MCPServerConnection(
        id=endpoint.mcp_server_id,
        name=integration.name,
        server_url=endpoint.url,
        transport=endpoint.transport,
        oauth_provider_mode=(
            MCPOAuthProviderMode.AUTO_DISCOVERY
            if oauth_client.provider_mode.discovers
            else MCPOAuthProviderMode.KNOWN_PROVIDER
        ),
        oauth_cimd_enabled=oauth_client.cimd_enabled,
        oauth_authorization_endpoint=oauth_client.authorization_url,
        oauth_token_endpoint=oauth_client.token_url,
        oauth_scopes=oauth_client.scopes or [],
    )


def make_integration_oauth_provider(
    server: MCPServerConnection,
    storage: IntegrationTokenStorage,
    *,
    authorization_request_handler: AuthorizationRequestHandler | None = None,
    requested_scopes: Sequence[str] = (),
    allowed_scopes: Collection[str] | None = None,
) -> OnyxOAuthClientProvider:
    provider = make_oauth_provider_with_storage(
        server,
        storage,
        authorization_request_handler=authorization_request_handler,
        requested_scopes=requested_scopes,
        allowed_scopes=allowed_scopes,
    )
    storage.bind_oauth_context(provider.context)
    return provider
