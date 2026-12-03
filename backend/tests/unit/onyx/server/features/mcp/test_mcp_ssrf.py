"""Guards the SSRF policy for outbound MCP traffic. Validation is driven by the
admin ``SSRF Protection`` setting: at the VALIDATE_* levels internal targets are
blocked; setting it to ``DISABLED`` re-opens RFC1918 *and* loopback together,
while cloud-metadata/link-local and unspecified stay blocked at every level. The
httpx transport validates every hop, and the store-time error message steers
operators to the right remedy."""

import asyncio
import socket

import httpx
import pytest

from onyx.auth import oauth_token_manager
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.mcp import ssrf as mcp_ssrf
from onyx.server.security.models import SecuritySettings, SSRFProtectionLevel
from onyx.server.security.store import _build_env_defaults
from onyx.utils.url import SSRFException

# IP literals (and a metadata name, blocked by name) so validation never
# performs real DNS.
NAMED_BLOCKED = ["http://metadata.google.internal/computeMetadata/v1/"]
METADATA_AND_UNSPECIFIED = [
    "http://169.254.169.254/latest/meta-data/",  # cloud metadata (link-local)
    "http://0.0.0.0/mcp",  # unspecified
]
LOOPBACK = ["http://127.0.0.1:8010/mcp"]
PRIVATE_HOSTS = [
    "http://10.0.0.5/mcp",
    "http://192.168.1.10:3000/mcp",
    "http://172.16.0.1/mcp",
]
PUBLIC_HOSTS = [
    "http://8.8.8.8/mcp",
    "https://1.1.1.1/mcp",
]

# Never reachable, even when SSRF protection is Disabled.
ALWAYS_BLOCKED = NAMED_BLOCKED + METADATA_AND_UNSPECIFIED


def _settings_with(level: SSRFProtectionLevel) -> SecuritySettings:
    return _build_env_defaults().model_copy(update={"ssrf_protection_level": level})


def _set_level(monkeypatch: pytest.MonkeyPatch, level: SSRFProtectionLevel) -> None:
    """Pin the effective SSRF level for the validators under test, bypassing the
    tenant-aware store (no DB in unit tests)."""
    settings = _settings_with(level)
    monkeypatch.setattr(mcp_ssrf, "get_security_settings", lambda: settings)
    monkeypatch.setattr(oauth_token_manager, "get_security_settings", lambda: settings)


@pytest.fixture(autouse=True)
def _default_level(monkeypatch: pytest.MonkeyPatch) -> None:
    """Default every test to the shipped default level unless it overrides.
    MCP validation is identical at VALIDATE_ALL and VALIDATE_LLM (only DISABLED
    relaxes it), so this just keeps the fixture aligned with the real default."""
    _set_level(monkeypatch, SSRFProtectionLevel.VALIDATE_ALL)


@pytest.mark.parametrize("url", ALWAYS_BLOCKED + LOOPBACK + PRIVATE_HOSTS)
def test_validate_blocks_internal_by_default(url: str) -> None:
    with pytest.raises(SSRFException):
        mcp_ssrf.validate_mcp_outbound_url(url)


@pytest.mark.parametrize("url", PUBLIC_HOSTS)
def test_validate_allows_public(url: str) -> None:
    assert mcp_ssrf.validate_mcp_outbound_url(url) == url


@pytest.mark.parametrize("url", PRIVATE_HOSTS)
def test_disabled_allows_private(url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    _set_level(monkeypatch, SSRFProtectionLevel.DISABLED)
    assert mcp_ssrf.validate_mcp_outbound_url(url) == url


@pytest.mark.parametrize("url", LOOPBACK)
def test_disabled_allows_loopback(url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Disabling SSRF protection opens private networks and loopback together —
    the legacy two-step (private without loopback) no longer exists."""
    _set_level(monkeypatch, SSRFProtectionLevel.DISABLED)
    assert mcp_ssrf.validate_mcp_outbound_url(url) == url


def test_localhost_follows_the_loopback_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The name localhost is loopback: refused where loopback is, reachable at
    Disabled."""
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 9000))
        ],
    )
    url = "http://localhost:9000/mcp"
    for level in (
        SSRFProtectionLevel.VALIDATE_ALL,
        SSRFProtectionLevel.ALLOW_PRIVATE_NETWORK,
    ):
        _set_level(monkeypatch, level)
        with pytest.raises(SSRFException):
            mcp_ssrf.validate_mcp_outbound_url(url)
    _set_level(monkeypatch, SSRFProtectionLevel.DISABLED)
    assert mcp_ssrf.validate_mcp_outbound_url(url) == url


@pytest.mark.parametrize("url", ALWAYS_BLOCKED)
def test_disabled_still_blocks_metadata_and_named_hosts(
    url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_level(monkeypatch, SSRFProtectionLevel.DISABLED)
    with pytest.raises(SSRFException):
        mcp_ssrf.validate_mcp_outbound_url(url)


@pytest.mark.parametrize("url", PRIVATE_HOSTS)
def test_allow_private_network_allows_private(
    url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_level(monkeypatch, SSRFProtectionLevel.ALLOW_PRIVATE_NETWORK)
    assert mcp_ssrf.validate_mcp_outbound_url(url) == url


@pytest.mark.parametrize("url", LOOPBACK)
def test_allow_private_network_blocks_loopback(
    url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ALLOW_PRIVATE_NETWORK opens RFC1918 LAN hosts but keeps loopback blocked —
    loopback reaches the app host itself, which needs the Disabled level."""
    _set_level(monkeypatch, SSRFProtectionLevel.ALLOW_PRIVATE_NETWORK)
    with pytest.raises(SSRFException):
        mcp_ssrf.validate_mcp_outbound_url(url)


@pytest.mark.parametrize("url", ALWAYS_BLOCKED)
def test_allow_private_network_still_blocks_metadata_and_named_hosts(
    url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_level(monkeypatch, SSRFProtectionLevel.ALLOW_PRIVATE_NETWORK)
    with pytest.raises(SSRFException):
        mcp_ssrf.validate_mcp_outbound_url(url)


def test_factory_uses_guard_transport() -> None:
    client = mcp_ssrf.mcp_ssrf_httpx_client_factory(headers={"X-Test": "1"})
    try:
        assert client.follow_redirects is True
        assert isinstance(client._transport, mcp_ssrf._SSRFGuardAsyncTransport)
    finally:
        asyncio.run(client.aclose())


def test_transport_blocks_before_network() -> None:
    """A redirect hop to an internal address is rejected at the transport layer,
    so validation fires before any socket is opened."""
    transport = mcp_ssrf._SSRFGuardAsyncTransport()
    request = httpx.Request("GET", "http://169.254.169.254/latest/meta-data/")
    with pytest.raises(SSRFException):
        asyncio.run(transport.handle_async_request(request))


def test_oauth_challenge_transport_delegates_same_url_posts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def run() -> None:
        delegated_requests: list[httpx.Request] = []

        def handle_delegated(request: httpx.Request) -> httpx.Response:
            delegated_requests.append(request)
            return httpx.Response(201, request=request)

        transport = mcp_ssrf._OAuthChallengeTransport(
            "https://mcp.example.com/mcp",
            "https://mcp.example.com/.well-known/oauth-protected-resource/mcp",
        )
        monkeypatch.setattr(
            transport, "_delegate", httpx.MockTransport(handle_delegated)
        )
        async with httpx.AsyncClient(transport=transport) as client:
            assert (await client.get("https://mcp.example.com/mcp")).status_code == 401
            assert (await client.get("https://mcp.example.com/mcp")).status_code == 204
            assert (await client.post("https://mcp.example.com/mcp")).status_code == 201

        assert [request.method for request in delegated_requests] == ["POST"]

    asyncio.run(run())


@pytest.mark.parametrize(
    "url", ["http://metadata.google.internal/x", "http://169.254.169.254/x"]
)
def test_error_hint_for_never_allowed_omits_remedy(url: str) -> None:
    """Metadata names and link-local addresses can't be opted into, so
    the message must not dangle the SSRF setting as a remedy."""
    with pytest.raises(OnyxError) as exc_info:
        mcp_ssrf.validate_mcp_url(url, "server_url", require_https=False)
    detail = exc_info.value.detail
    assert exc_info.value.error_code == OnyxErrorCode.INVALID_INPUT
    assert "never permitted" in detail
    assert "SSRF Protection" not in detail


def test_error_hint_for_private_points_at_allow_private_network() -> None:
    """A private LAN target opens at Allow Private Network, so steer there rather
    than all the way to Disabled."""
    with pytest.raises(OnyxError) as exc_info:
        mcp_ssrf.validate_mcp_url(
            "http://10.0.0.5/mcp", "server_url", require_https=False
        )
    detail = exc_info.value.detail
    assert "SSRF Protection to Allow Private Network" in detail
    assert "never permitted" not in detail


@pytest.mark.parametrize(
    "url", ["http://127.0.0.1:8010/mcp", "http://localhost:8010/mcp"]
)
def test_error_hint_for_loopback_points_at_disabled(url: str) -> None:
    """Loopback reaches the app host itself, so it needs the Disabled level."""
    with pytest.raises(OnyxError) as exc_info:
        mcp_ssrf.validate_mcp_url(url, "server_url", require_https=False)
    detail = exc_info.value.detail
    assert "SSRF Protection to Disabled" in detail
    assert "never permitted" not in detail


def test_a_malformed_url_is_a_field_error() -> None:
    with pytest.raises(OnyxError) as exc_info:
        mcp_ssrf.validate_mcp_url("http://[::1", "server_url", require_https=False)
    assert exc_info.value.error_code == OnyxErrorCode.INVALID_INPUT
    assert "server_url" in exc_info.value.detail


def test_store_time_allows_loopback_when_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With SSRF protection Disabled, a loopback MCP server URL saves cleanly (the
    fetch-time transport guard applies the same policy)."""
    _set_level(monkeypatch, SSRFProtectionLevel.DISABLED)
    mcp_ssrf.validate_mcp_url(
        "http://127.0.0.1:8010/mcp", "server_url", require_https=False
    )


def test_oauth_endpoint_rejects_http_at_store_time() -> None:
    """http OAuth endpoints must fail at save time, matching the fetch-time
    https_only check, so a saved server can't silently fail the OAuth flow."""
    with pytest.raises(OnyxError) as exc_info:
        mcp_ssrf.validate_mcp_url(
            "http://token.example.com/token", "oauth_token_endpoint", require_https=True
        )
    detail = exc_info.value.detail
    assert "https" in detail.lower()
    # Scheme failure shouldn't tack on the private-network hint.
    assert "SSRF Protection" not in detail


def test_server_url_allows_http() -> None:
    mcp_ssrf.validate_mcp_url("http://8.8.8.8/mcp", "server_url", require_https=False)


def test_async_guard_offloads_validation_and_preserves_tenant_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading

    from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR

    validation_threads: list[int] = []
    tenant_ids: list[str | None] = []
    loop_threads: list[int] = []

    def validate(url: str) -> str:
        validation_threads.append(threading.get_ident())
        tenant_ids.append(CURRENT_TENANT_ID_CONTEXTVAR.get())
        return url

    async def send(
        _transport: httpx.AsyncHTTPTransport, request: httpx.Request
    ) -> httpx.Response:
        loop_threads.append(threading.get_ident())
        return httpx.Response(200, request=request)

    async def run() -> None:
        token = CURRENT_TENANT_ID_CONTEXTVAR.set("discovery-test-tenant")
        try:
            async with mcp_ssrf.mcp_ssrf_httpx_client_factory() as client:
                await client.get("https://example.com/mcp")
        finally:
            CURRENT_TENANT_ID_CONTEXTVAR.reset(token)

    monkeypatch.setattr(mcp_ssrf, "validate_mcp_outbound_url", validate)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    asyncio.run(run())
    assert len(validation_threads) == 1
    assert validation_threads[0] != loop_threads[0]
    assert tenant_ids == ["discovery-test-tenant"]
