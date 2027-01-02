"""Guards the SSRF policy for outbound MCP traffic. Validation is driven by the
admin ``SSRF Protection`` setting: at the VALIDATE_* levels internal targets are
blocked; setting it to ``DISABLED`` re-opens RFC1918 *and* loopback together,
while cloud-metadata/link-local and unspecified stay blocked at every level. The
httpx transport validates every hop, and the store-time error message steers
operators to the right remedy."""

import asyncio
import socket
from collections.abc import Awaitable, Callable

import httpx2
import pytest

from onyx.auth import oauth_token_manager
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.mcp import ssrf as mcp_ssrf
from onyx.server.security.models import SecuritySettings, SSRFProtectionLevel
from onyx.server.security.store import _build_env_defaults
from onyx.utils.url import SSRFException
from onyx.utils.url_httpx2 import SSRFGuardAsyncClient, SSRFGuardAsyncTransport

# IP literals (and a metadata name, blocked by name) so validation never
# performs real DNS.
NAMED_BLOCKED = ["http://metadata.google.internal/computeMetadata/v1/"]
METADATA_AND_UNSPECIFIED = [
    "http://169.254.169.254/latest/meta-data/",  # cloud metadata (link-local)
    "http://0.0.0.0/mcp",  # unspecified
]
LOOPBACK = ["http://127.0.0.1:8010/mcp", "http://localhost:9000/mcp"]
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


def test_factory_returns_a_guarded_client() -> None:
    client = mcp_ssrf.mcp_ssrf_httpx_client_factory(headers={"X-Test": "1"})
    try:
        assert client.follow_redirects is True
        assert isinstance(client, SSRFGuardAsyncClient)
        assert isinstance(client._transport, SSRFGuardAsyncTransport)
    finally:
        asyncio.run(client.aclose())


@pytest.mark.parametrize(
    "url", ["http://169.254.169.254/latest/meta-data/", "http://10.0.0.5/mcp"]
)
def test_client_refuses_an_internal_target_before_connecting(url: str) -> None:
    async def run() -> None:
        async with mcp_ssrf.mcp_ssrf_httpx_client_factory() as client:
            await client.get(url)

    with pytest.raises(SSRFException):
        asyncio.run(run())


def test_client_follows_the_level_it_was_built_at(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """At Disabled a loopback server is not refused; the closed port fails the
    connection instead."""
    _set_level(monkeypatch, SSRFProtectionLevel.DISABLED)

    async def run(port: int) -> None:
        async with mcp_ssrf.mcp_ssrf_httpx_client_factory() as client:
            await client.get(f"http://127.0.0.1:{port}/mcp")

    # The bound socket does not listen and holds the port, so the connection
    # is refused and no other process can take the port.
    with socket.socket() as probe, pytest.raises(httpx2.ConnectError):
        probe.bind(("127.0.0.1", 0))
        asyncio.run(run(probe.getsockname()[1]))


def test_oauth_challenge_transport_delegates_same_url_posts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def run() -> None:
        delegated_requests: list[httpx2.Request] = []

        def handle_delegated(request: httpx2.Request) -> httpx2.Response:
            delegated_requests.append(request)
            return httpx2.Response(201, request=request)

        transport = mcp_ssrf._OAuthChallengeTransport(
            "https://mcp.example.com/mcp",
            "https://mcp.example.com/.well-known/oauth-protected-resource/mcp",
        )
        monkeypatch.setattr(
            transport, "_delegate", httpx2.MockTransport(handle_delegated)
        )
        async with httpx2.AsyncClient(transport=transport) as client:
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


@pytest.mark.parametrize("url", LOOPBACK)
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
    assert "SSRF Protection" not in detail


def test_server_url_allows_http() -> None:
    mcp_ssrf.validate_mcp_url("http://8.8.8.8/mcp", "server_url", require_https=False)


_ANSWER = b'data: {"jsonrpc":"2.0","id":1,"result":{}}\n\n'


_AfterAnswer = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]


class _AnswerServer:
    """A loopback server that sends `_ANSWER` to each request, then `after`."""

    def __init__(self, after: _AfterAnswer):
        self.after = after
        self.connections = 0
        self.closed = asyncio.Event()

    async def handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self.connections += 1
        try:
            while head := await reader.readuntil(b"\r\n\r\n"):
                if b"content-length: 2" in head.lower():
                    await reader.readexactly(2)
                writer.write(
                    b"HTTP/1.1 200 OK\r\ncontent-type: text/event-stream\r\n"
                    b"transfer-encoding: chunked\r\n\r\n"
                )
                writer.write(b"%x\r\n%s\r\n" % (len(_ANSWER), _ANSWER))
                await writer.drain()
                await self.after(reader, writer)
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            self.closed.set()
            writer.close()


async def _read_answers(
    server: _AnswerServer,
    client: httpx2.AsyncClient | None = None,
    *,
    count: int = 2,
    method: str = "POST",
) -> None:
    """Read the first event of each answer, then close it, as the MCP SDK does."""
    listener = await asyncio.start_server(server.handle, "127.0.0.1", 0)
    url = f"http://127.0.0.1:{listener.sockets[0].getsockname()[1]}/mcp"
    async with listener, client or mcp_ssrf.mcp_ssrf_httpx_client_factory() as http:
        for _ in range(count):
            body = b"{}" if method == "POST" else None
            async with http.stream(method, url, content=body) as response:
                async for chunk in response.aiter_raw():
                    assert chunk == _ANSWER
                    await response.aclose()
                    break
        if server.connections == count:
            await asyncio.wait_for(server.closed.wait(), 5)


async def _end_answer(_reader: object, writer: asyncio.StreamWriter) -> None:
    writer.write(b"0\r\n\r\n")
    await writer.drain()


async def _stay_open(reader: asyncio.StreamReader, _writer: object) -> None:
    await reader.read()  # until the client closes the connection


async def _send_without_end(_reader: object, writer: asyncio.StreamWriter) -> None:
    while True:
        writer.write(b"%x\r\n%s\r\n" % (16384, b"x" * 16384))
        await writer.drain()


async def _break_the_framing(_reader: object, writer: asyncio.StreamWriter) -> None:
    writer.write(b"not a chunk\r\n")
    await writer.drain()


def test_an_answer_closed_early_leaves_its_connection_for_the_next_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_level(monkeypatch, SSRFProtectionLevel.DISABLED)
    monkeypatch.setattr(mcp_ssrf, "_ANSWER_END_TIMEOUT", 5)

    async def run() -> int:
        server = _AnswerServer(_end_answer)
        await _read_answers(server, count=3)
        return server.connections

    assert asyncio.run(run()) == 1


@pytest.mark.parametrize("after", [_stay_open, _send_without_end, _break_the_framing])
def test_an_answer_without_an_end_closes_its_connection(
    after: _AfterAnswer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_level(monkeypatch, SSRFProtectionLevel.DISABLED)
    # The size limit, not the time, must stop a server that never stops sending.
    monkeypatch.setattr(
        mcp_ssrf,
        "_ANSWER_END_TIMEOUT",
        3600 if after is _send_without_end else 0.05,
    )

    async def run() -> int:
        server = _AnswerServer(after)
        await asyncio.wait_for(_read_answers(server), 10)
        return server.connections

    assert asyncio.run(run()) == 2


def test_the_end_of_an_answer_counts_toward_the_response_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_level(monkeypatch, SSRFProtectionLevel.DISABLED)
    monkeypatch.setattr(mcp_ssrf, "_ANSWER_END_TIMEOUT", 3600)
    budget = mcp_ssrf.ResponseBudget(len(_ANSWER) + 1)

    async def run() -> None:
        server = _AnswerServer(_send_without_end)
        client = budget.attach(mcp_ssrf.mcp_ssrf_httpx_client_factory())
        await asyncio.wait_for(_read_answers(server, client, count=1), 10)

    asyncio.run(run())
    assert budget.read > budget.max_bytes


def test_the_stream_of_a_get_closes_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_level(monkeypatch, SSRFProtectionLevel.DISABLED)
    monkeypatch.setattr(mcp_ssrf, "_ANSWER_END_TIMEOUT", 3600)

    async def run() -> int:
        server = _AnswerServer(_stay_open)
        await asyncio.wait_for(_read_answers(server, method="GET"), 10)
        return server.connections

    assert asyncio.run(run()) == 2


def test_a_cancelled_request_does_not_wait_for_the_end_of_its_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """On protocol 2026-07-28, the closed connection tells the server to stop."""
    _set_level(monkeypatch, SSRFProtectionLevel.DISABLED)
    monkeypatch.setattr(mcp_ssrf, "_ANSWER_END_TIMEOUT", 3600)

    async def run() -> None:
        server = _AnswerServer(_stay_open)
        listener = await asyncio.start_server(server.handle, "127.0.0.1", 0)
        url = f"http://127.0.0.1:{listener.sockets[0].getsockname()[1]}/mcp"
        first = asyncio.Event()

        async def read() -> None:
            async with client.stream("POST", url, content=b"{}") as response:
                async for _ in response.aiter_raw():
                    first.set()

        async with listener, mcp_ssrf.mcp_ssrf_httpx_client_factory() as client:
            task = asyncio.create_task(read())
            arrived = asyncio.create_task(first.wait())
            await asyncio.wait(
                {task, arrived}, timeout=10, return_when=asyncio.FIRST_COMPLETED
            )
            if task.done():
                task.result()
            assert arrived.done()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 10)
            await asyncio.wait_for(server.closed.wait(), 10)

    asyncio.run(run())


def test_a_request_that_a_reused_connection_loses_is_not_sent_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The server may have run the tool of a request before it dropped the
    connection, so the client reports the failure and does not repeat it."""
    _set_level(monkeypatch, SSRFProtectionLevel.DISABLED)
    monkeypatch.setattr(mcp_ssrf, "_ANSWER_END_TIMEOUT", 5)
    connections = 0
    received: list[bytes] = []

    async def handle(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        nonlocal connections
        connections += 1
        try:
            await reader.readuntil(b"\r\n\r\n")
            received.append(await reader.readexactly(5))
            writer.write(
                b"HTTP/1.1 200 OK\r\ncontent-type: text/event-stream\r\n"
                b"content-length: %d\r\n\r\n%s" % (len(_ANSWER), _ANSWER)
            )
            await writer.drain()
            await reader.readuntil(b"\r\n\r\n")
            received.append(await reader.readexactly(5))
        except asyncio.IncompleteReadError:
            pass
        finally:
            writer.close()

    async def run() -> None:
        listener = await asyncio.start_server(handle, "127.0.0.1", 0)
        url = f"http://127.0.0.1:{listener.sockets[0].getsockname()[1]}/mcp"
        async with listener, mcp_ssrf.mcp_ssrf_httpx_client_factory() as client:
            await client.post(url, content=b"first")
            with pytest.raises(httpx2.RemoteProtocolError):
                await client.post(url, content=b"calls")

    asyncio.run(asyncio.wait_for(run(), 10))
    assert connections == 1
    assert received == [b"first", b"calls"]
