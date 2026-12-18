import asyncio
import secrets
from collections.abc import Sequence

import httpx2
from mcp.client.auth import PKCEParameters
from mcp.client.auth.exceptions import OAuthRegistrationError
from mcp.client.auth.utils import (
    build_oauth_authorization_server_metadata_discovery_urls,
    build_protected_resource_metadata_discovery_urls,
    create_oauth_metadata_request,
    extract_resource_metadata_from_www_auth,
    extract_scope_from_www_auth,
    get_client_metadata_scopes,
    handle_auth_metadata_response,
    handle_protected_resource_response,
)
from mcp.shared.auth_utils import check_resource_allowed, resource_url_from_server_url

from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.oauth.protocol import token_endpoint_auth_method_for
from onyx.server.features.mcp.client_metadata import (
    CODE_RESPONSE_TYPE,
    mcp_oauth_redirect_uri,
    validated_mcp_oauth_client_metadata_url,
)
from onyx.server.features.mcp.models import (
    MCPOAuthDiscoveryResponse,
    OAuthServerMetadata,
)
from onyx.server.features.mcp.ssrf import ResponseBudget, mcp_ssrf_httpx_client_factory
from onyx.utils.logger import setup_logger
from onyx.utils.url import SSRFException

logger = setup_logger()

AUTHORIZATION_CHECK_TIMEOUT_SECONDS = 5.0
# A member can start discovery for any URL, so a server must not make Onyx
# read an unbounded body into memory.
_MAX_DISCOVERY_BYTES = 5 * 1024 * 1024


def _discovery_client() -> httpx2.AsyncClient:
    return ResponseBudget(_MAX_DISCOVERY_BYTES).attach(
        mcp_ssrf_httpx_client_factory(timeout=httpx2.Timeout(5))
    )


async def discover_oauth_capabilities(
    server_url: str, *, challenge_url: str | None = None
) -> tuple[MCPOAuthDiscoveryResponse, str | None]:
    """The OAuth capabilities, and the RFC 9728 ``resource_name`` of the
    protected resource metadata."""
    try:
        async with asyncio.timeout(15):
            return await _discover_oauth_capabilities(server_url, challenge_url)
    except (httpx2.HTTPError, TimeoutError, ValueError, SSRFException):
        return MCPOAuthDiscoveryResponse(status="unreachable"), None


async def discover_servers_scopes(
    server_urls: Sequence[str], *, strict: bool = False
) -> list[str]:
    """The scopes that one sign-in asks for to use all of ``server_urls``,
    discovered in parallel. For each server, the SDK's scope selection of the
    MCP spec: the scope of its WWW-Authenticate challenge, else the
    scopes_supported of its protected resource metadata, else those of its
    authorization server. A server that cannot be reached adds none, or,
    with ``strict``, fails the read: a list to show must be complete."""
    discovered = await asyncio.gather(
        *(_discover_server_scopes(server_url) for server_url in server_urls)
    )
    if strict and any(scopes is None for scopes in discovered):
        raise OnyxError(
            OnyxErrorCode.BAD_GATEWAY,
            "Could not read the scopes of each server. Try again.",
        )
    return list(dict.fromkeys(scope for scopes in discovered for scope in scopes or ()))


async def _discover_server_scopes(server_url: str) -> list[str] | None:
    """None: the server could not be reached, or it answered with a server
    error and no scope source could be read."""
    try:
        async with (
            asyncio.timeout(15),
            _discovery_client() as client,
        ):
            metadata = await _discover_metadata(client, server_url, None)
    except (httpx2.HTTPError, TimeoutError, ValueError, SSRFException):
        logger.warning("Could not discover the scopes of an MCP server")
        return None
    scope = get_client_metadata_scopes(
        metadata.challenge_scope,
        metadata.resource_metadata,
        metadata.authorization_server,
    )
    if metadata.saw_server_error and not (
        metadata.challenge_scope
        or metadata.resource_metadata
        or metadata.authorization_server
    ):
        logger.warning("An MCP server answered its scope metadata with an error")
        return None
    return scope.split() if scope else []


async def authorization_request_accepted(authorization_url: str) -> bool | None:
    """Whether the provider answers an authorization request without an error.
    None when this server cannot reach the provider or is rate limited."""
    try:
        async with (
            asyncio.timeout(AUTHORIZATION_CHECK_TIMEOUT_SECONDS),
            mcp_ssrf_httpx_client_factory() as client,
            # Only the status matters, so the page body is never read.
            client.stream("GET", authorization_url, follow_redirects=False) as response,
        ):
            status_code = response.status_code
    except (httpx2.HTTPError, SSRFException, TimeoutError):
        logger.warning("Could not pre-check the MCP OAuth authorization request")
        return None
    if status_code == httpx2.codes.TOO_MANY_REQUESTS:
        return None
    return status_code < 400


async def _client_metadata_accepted(
    authorization_endpoint: str, server_url: str
) -> bool | None:
    client_id = validated_mcp_oauth_client_metadata_url()
    if client_id is None:
        return False
    authorization_url = httpx2.URL(authorization_endpoint).copy_merge_params(
        {
            "response_type": CODE_RESPONSE_TYPE,
            "client_id": client_id,
            "redirect_uri": mcp_oauth_redirect_uri(),
            "state": secrets.token_urlsafe(32),
            "code_challenge": PKCEParameters.generate().code_challenge,
            "code_challenge_method": "S256",
            "resource": resource_url_from_server_url(server_url),
        }
    )
    return await authorization_request_accepted(str(authorization_url))


async def _discover_metadata(
    client: httpx2.AsyncClient, server_url: str, challenge_url: str | None
) -> OAuthServerMetadata:
    """The challenge, the protected resource metadata (path-suffixed URL
    first, and a ``resource`` that is a prefix of the server URL, as the SDK
    accepts: Google publishes ``.../mcp`` for ``.../mcp/v1``) and the
    authorization server metadata of one MCP server."""
    found = OAuthServerMetadata()
    if challenge_url is None:
        # An SSE endpoint can keep a GET body open forever.
        async with client.stream("GET", server_url) as response:
            challenge_url = extract_resource_metadata_from_www_auth(response)
            found.challenge_scope = extract_scope_from_www_auth(response)
    for url in build_protected_resource_metadata_discovery_urls(
        challenge_url, server_url
    ):
        response = await client.send(create_oauth_metadata_request(url))
        found.saw_server_error |= response.status_code >= 500
        resource_metadata = await handle_protected_resource_response(response)
        if resource_metadata and check_resource_allowed(
            requested_resource=resource_url_from_server_url(server_url),
            configured_resource=str(resource_metadata.resource),
        ):
            found.resource_metadata = resource_metadata
            break
    for url in build_oauth_authorization_server_metadata_discovery_urls(
        (
            str(found.resource_metadata.authorization_servers[0])
            if found.resource_metadata is not None
            else None
        ),
        server_url,
    ):
        response = await client.send(create_oauth_metadata_request(url))
        found.saw_server_error |= response.status_code >= 500
        _, metadata = await handle_auth_metadata_response(response)
        if metadata:
            found.authorization_server = metadata
            break
    return found


async def _discover_oauth_capabilities(
    server_url: str, challenge_url: str | None
) -> tuple[MCPOAuthDiscoveryResponse, str | None]:
    async with _discovery_client() as client:
        found = await _discover_metadata(client, server_url, challenge_url)
    metadata = found.authorization_server
    resource_name = (
        found.resource_metadata.resource_name
        if found.resource_metadata is not None
        else None
    )
    if metadata is None:
        return (
            MCPOAuthDiscoveryResponse(
                status="unreachable" if found.saw_server_error else "metadata_missing"
            ),
            resource_name,
        )
    supports_client_metadata = (
        await _client_metadata_accepted(
            str(metadata.authorization_endpoint), server_url
        )
        if metadata.client_id_metadata_document_supported
        else False
    )
    return (
        MCPOAuthDiscoveryResponse(
            status="metadata_found",
            supports_automatic_registration=bool(
                metadata.registration_endpoint or supports_client_metadata is not False
            ),
            supports_client_metadata=supports_client_metadata,
            authorization_endpoint=str(metadata.authorization_endpoint),
            token_endpoint=str(metadata.token_endpoint),
            token_endpoint_auth_method=token_endpoint_auth_method_for(
                metadata.token_endpoint_auth_methods_supported
            ),
        ),
        resource_name,
    )


def oauth_setup_error(error: Exception) -> OnyxError:
    """Do not expose upstream response bodies, URLs, or credentials to the browser."""
    if isinstance(error, ExceptionGroup):
        errors = [oauth_setup_error(child) for child in error.exceptions]
        return next(
            (item for item in errors if item.extra != {"oauth_error": "oauth_failed"}),
            errors[0],
        )
    # Our own OnyxErrors carry no upstream text.
    if isinstance(error, OnyxError):
        return error
    if isinstance(error, OAuthRegistrationError):
        return OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Automatic OAuth client registration failed. Use your own OAuth client, or check the provider's registration requirements.",
            extra={"oauth_error": "client_registration_failed"},
        )
    if isinstance(error, (httpx2.HTTPError, TimeoutError)):
        return OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Could not reach the OAuth provider. Check the server URL and try again.",
            extra={"oauth_error": "connection_failed"},
        )
    return OnyxError(
        OnyxErrorCode.INVALID_INPUT,
        "OAuth setup failed. Check the provider's OAuth settings and try again.",
        extra={"oauth_error": "oauth_failed"},
    )
