"""SSRF protection for outbound MCP traffic.

The MCP SDK builds its own URLs from server responses (WWW-Authenticate, OAuth
metadata, redirects, dynamic client registration), so validating the stored
``server_url`` alone is insufficient. The SDK gets an SSRF-guarded httpx2
client, so every request it makes — each redirect hop, discovery,
registration, and token request — connects only to an allowed address.
"""

from collections.abc import AsyncIterator

import httpx2
from mcp.shared._httpx_utils import McpHttpClientFactory

from onyx.auth.oauth_token_manager import validate_oauth_endpoint_url
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.security.models import outbound_ssrf_params, ssrf_error_hint
from onyx.server.security.store import get_security_settings
from onyx.utils.url import (
    OutboundSSRFParams,
    SSRFException,
    validate_outbound_http_url,
)
from onyx.utils.url_httpx2 import SSRFGuardAsyncClient, SSRFGuardAsyncTransport

_MCP_DEFAULT_TIMEOUT = 30.0
_MCP_DEFAULT_SSE_READ_TIMEOUT = 300.0


def _mcp_ssrf_params() -> OutboundSSRFParams:
    """Driven by the admin ``SSRF Protection`` setting: at the VALIDATE_* levels
    private/internal targets are blocked; when DISABLED, private + loopback
    become reachable while cloud-metadata/link-local stays blocked."""
    return outbound_ssrf_params(get_security_settings().ssrf_protection_level)


def validate_mcp_outbound_url(url: str, *, resolve_dns: bool = True) -> str:
    """SSRF guard for a URL the backend fetches in an MCP flow.
    ``resolve_dns=False`` skips the DNS lookup at store time — the guarded
    client checks the address it connects to on every fetch."""
    return validate_outbound_http_url(
        url, **_mcp_ssrf_params()._asdict(), resolve_dns=resolve_dns
    )


class _OAuthChallengeTransport(httpx2.AsyncBaseTransport):
    """Drive OAuth with a local challenge and authenticated completion response."""

    def __init__(self, server_url: str, metadata_url: str) -> None:
        self._server_url = httpx2.URL(server_url)
        self._metadata_url = metadata_url
        self._challenged = False
        self._delegate = SSRFGuardAsyncTransport(_mcp_ssrf_params())

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        if request.method == "GET" and request.url == self._server_url:
            if not self._challenged:
                self._challenged = True
                return httpx2.Response(
                    status_code=401,
                    headers={
                        "WWW-Authenticate": (
                            f'Bearer resource_metadata="{self._metadata_url}"'
                        )
                    },
                    request=request,
                )
            # The SDK retries the original request after storing the token. The
            # OAuth connection is complete; no MCP request is needed here.
            return httpx2.Response(status_code=204, request=request)

        return await self._delegate.handle_async_request(request)

    async def aclose(self) -> None:
        await self._delegate.aclose()


class ResponseTooLarge(httpx2.HTTPError):
    def __init__(self) -> None:
        super().__init__("The response is larger than the limit.")


class ResponseBudget:
    """A byte limit that the response bodies of the clients attached to it
    share."""

    def __init__(self, max_bytes: int) -> None:
        self.max_bytes = max_bytes
        self.read = 0

    def attach(self, client: httpx2.AsyncClient) -> httpx2.AsyncClient:
        """The limit counts bytes on the wire, and a small compressed body
        can decode to a very large one. So the client asks for no
        compression and refuses a compressed body. A request built outside
        the client, such as an OAuth metadata request of the MCP SDK, does not
        take the client headers, so a hook sets the header on each request."""

        async def identity(request: httpx2.Request) -> None:
            request.headers["Accept-Encoding"] = "identity"

        async def bound(response: httpx2.Response) -> None:
            encoding = response.headers.get("Content-Encoding", "identity")
            if encoding.strip().lower() not in ("", "identity"):
                raise ResponseTooLarge
            if isinstance(response.stream, httpx2.AsyncByteStream):
                response.stream = _BoundedStream(response.stream, self)

        client.event_hooks["request"].append(identity)
        client.event_hooks["response"].append(bound)
        return client


class _BoundedStream(httpx2.AsyncByteStream):
    def __init__(self, stream: httpx2.AsyncByteStream, budget: ResponseBudget) -> None:
        self._stream = stream
        self._budget = budget

    async def __aiter__(self) -> AsyncIterator[bytes]:
        async for chunk in self._stream:
            self._budget.read += len(chunk)
            if self._budget.read > self._budget.max_bytes:
                raise ResponseTooLarge
            yield chunk

    async def aclose(self) -> None:
        await self._stream.aclose()


def mcp_ssrf_httpx_client_factory(
    headers: dict[str, str] | None = None,
    timeout: httpx2.Timeout | None = None,
    auth: httpx2.Auth | None = None,
) -> httpx2.AsyncClient:
    """Drop-in replacement for the MCP SDK's default client factory that
    returns an SSRF-guarded client. Signature matches ``McpHttpClientFactory``."""
    return SSRFGuardAsyncClient(
        _mcp_ssrf_params(),
        auth=auth,
        follow_redirects=True,
        headers=headers,
        timeout=timeout
        or httpx2.Timeout(_MCP_DEFAULT_TIMEOUT, read=_MCP_DEFAULT_SSE_READ_TIMEOUT),
    )


def bounded_mcp_ssrf_httpx_client_factory(
    budget: ResponseBudget,
) -> McpHttpClientFactory:
    """``mcp_ssrf_httpx_client_factory`` with each client attached to
    ``budget``, for the MCP SDK's ``httpx_client_factory``."""

    def factory(
        headers: dict[str, str] | None = None,
        timeout: httpx2.Timeout | None = None,
        auth: httpx2.Auth | None = None,
    ) -> httpx2.AsyncClient:
        return budget.attach(
            mcp_ssrf_httpx_client_factory(headers=headers, timeout=timeout, auth=auth)
        )

    return factory


def mcp_oauth_challenge_httpx_client_factory(
    server_url: str,
    metadata_url: str,
    auth: httpx2.Auth,
    timeout: httpx2.Timeout,
) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(
        auth=auth,
        follow_redirects=True,
        timeout=timeout,
        transport=_OAuthChallengeTransport(server_url, metadata_url),
    )


def validate_mcp_url(url: str | None, field: str, *, require_https: bool) -> None:
    """Store-time SSRF guard for a curator-supplied URL; raises ``OnyxError`` as
    a field-level frontend error. ``require_https`` routes OAuth endpoints through
    the same validator the token exchange uses, so a URL that saves can't be
    rejected later. Structural-only (``resolve_dns=False``): rejects bad
    scheme/credentials/blocked hosts and literal internal IPs but doesn't resolve
    hostnames, so a transient/internal-DNS host doesn't block a save; fetch-time
    guards resolve DNS and cover SDK redirects/rebinding."""
    if not url:
        return
    validator = (
        validate_oauth_endpoint_url if require_https else validate_mcp_outbound_url
    )
    try:
        validator(url, resolve_dns=False)
    except (SSRFException, ValueError) as e:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"Invalid {field}: {e}{ssrf_error_hint(url, e)}",
        )
