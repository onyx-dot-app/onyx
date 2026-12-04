import asyncio
import secrets

import httpx2
from mcp.client.auth import PKCEParameters
from mcp.client.auth.exceptions import OAuthRegistrationError
from mcp.client.auth.utils import (
    build_oauth_authorization_server_metadata_discovery_urls,
    build_protected_resource_metadata_discovery_urls,
    create_oauth_metadata_request,
    extract_resource_metadata_from_www_auth,
    handle_auth_metadata_response,
    handle_protected_resource_response,
)
from mcp.shared.auth_utils import check_resource_allowed, resource_url_from_server_url

from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.mcp.client_metadata import (
    CODE_RESPONSE_TYPE,
    mcp_oauth_redirect_uri,
    validated_mcp_oauth_client_metadata_url,
)
from onyx.server.features.mcp.models import MCPOAuthDiscoveryResponse
from onyx.server.features.mcp.ssrf import mcp_ssrf_httpx_client_factory
from onyx.utils.logger import setup_logger
from onyx.utils.url import SSRFException

logger = setup_logger()

AUTHORIZATION_CHECK_TIMEOUT_SECONDS = 5.0


async def discover_oauth_capabilities(
    server_url: str, *, challenge_url: str | None = None
) -> MCPOAuthDiscoveryResponse:
    try:
        async with asyncio.timeout(15):
            return await _discover_oauth_capabilities(server_url, challenge_url)
    except (httpx2.HTTPError, TimeoutError, ValueError, SSRFException):
        return MCPOAuthDiscoveryResponse(status="unreachable")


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
    # 5xx counts too: Sentry and Canva answer 500 for an unreadable document.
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


async def _discover_oauth_capabilities(
    server_url: str, challenge_url: str | None
) -> MCPOAuthDiscoveryResponse:
    saw_server_error = False
    async with mcp_ssrf_httpx_client_factory(timeout=httpx2.Timeout(5)) as client:
        if challenge_url is None:
            # An SSE endpoint can keep a GET body open forever.
            async with client.stream("GET", server_url) as response:
                challenge_url = extract_resource_metadata_from_www_auth(response)
        auth_server_url: str | None = None
        for url in build_protected_resource_metadata_discovery_urls(
            challenge_url, server_url
        ):
            response = await client.send(create_oauth_metadata_request(url))
            saw_server_error |= response.status_code >= 500
            resource_metadata = await handle_protected_resource_response(response)
            if resource_metadata and check_resource_allowed(
                requested_resource=resource_url_from_server_url(server_url),
                configured_resource=str(resource_metadata.resource),
            ):
                auth_server_url = str(resource_metadata.authorization_servers[0])
                break
        for url in build_oauth_authorization_server_metadata_discovery_urls(
            auth_server_url, server_url
        ):
            response = await client.send(create_oauth_metadata_request(url))
            saw_server_error |= response.status_code >= 500
            _, metadata = await handle_auth_metadata_response(response)
            if metadata:
                supports_client_metadata = (
                    await _client_metadata_accepted(
                        str(metadata.authorization_endpoint), server_url
                    )
                    if metadata.client_id_metadata_document_supported
                    else False
                )
                return MCPOAuthDiscoveryResponse(
                    status="metadata_found",
                    supports_automatic_registration=bool(
                        metadata.registration_endpoint
                        or supports_client_metadata is not False
                    ),
                    supports_client_metadata=supports_client_metadata,
                    authorization_endpoint=str(metadata.authorization_endpoint),
                    token_endpoint=str(metadata.token_endpoint),
                )
    return MCPOAuthDiscoveryResponse(
        status="unreachable" if saw_server_error else "metadata_missing"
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
