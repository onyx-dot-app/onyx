"""Exercise destination enforcement through real proxy and upstream sockets."""

from __future__ import annotations

import asyncio
import base64
import socket
import ssl
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from mitmproxy.proxy import server_hooks
from mitmproxy.tools.dump import DumpMaster

from onyx.cache.interface import CacheBackend
from onyx.sandbox_proxy import approval_cache, server
from onyx.sandbox_proxy.addons import gate
from onyx.sandbox_proxy.addons.gate import GateAddon
from onyx.sandbox_proxy.credential_injection import CredentialInjectionDispatcher
from onyx.sandbox_proxy.destination_policy import (
    UpstreamEventLoop,
    parse_destination_policy,
)
from onyx.sandbox_proxy.request_evaluator import RequestEvaluator
from onyx.sandbox_proxy.resolvers.integration import IntegrationResolver
from onyx.sandbox_proxy.resolvers.mcp_matching import CraftMCPTarget
from onyx.server.security.models import SSRFProtectionLevel
from tests.unit.fakes import FakeCache
from tests.unit.sandbox_proxy.conftest import (
    NoMatchedRequest,
    StubResolver,
    bind_same_port,
    make_resolved_sandbox,
    make_tls_context,
    mcp_targets,
    unused_cache,
    usable_ids,
    wait_for_proxy_listener,
)

if TYPE_CHECKING:
    from socket import _RetAddress

_HOST: str = "upstream.test"


@asynccontextmanager
async def _upstream(
    address: str | socket.socket, ssl_context: ssl.SSLContext | None = None
) -> AsyncIterator[tuple[int, list[bytes]]]:
    requests: list[bytes] = []

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        index: int = len(requests)
        requests.append(b"")  # Count accepted connections, including empty requests.
        try:
            try:
                requests[index] = await reader.readuntil(b"\r\n\r\n")
            except asyncio.IncompleteReadError as exc:
                requests[index] = exc.partial
                return
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok"
            )
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    upstream: asyncio.Server = (
        await asyncio.start_server(serve, sock=address, ssl=ssl_context)
        if isinstance(address, socket.socket)
        else await asyncio.start_server(serve, address, 0, ssl=ssl_context)
    )
    try:
        yield upstream.sockets[0].getsockname()[1], requests
    finally:
        upstream.close()
        await upstream.wait_closed()


@asynccontextmanager
async def _proxy(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    address: str,
    api_port: int,
    barrier: "_ConnectionBarrier | None" = None,
    addresses: "_ConnectionAddresses | None" = None,
    integration_resolver: IntegrationResolver | None = None,
    evaluator: RequestEvaluator | None = None,
    dispatcher: CredentialInjectionDispatcher | None = None,
    connection_strategy: str = "eager",
    session_id: UUID | None = None,
    cache_factory: Callable[[str], CacheBackend] = unused_cache,
) -> AsyncIterator[int]:
    monkeypatch.setattr(server, "SANDBOX_PROXY_LISTEN_HOST", address)
    monkeypatch.setattr(server, "SANDBOX_PROXY_LISTEN_PORT", 0)
    monkeypatch.setattr(server, "_MITM_CONFDIR", str(tmp_path / f"mitm-{api_port}"))
    master: DumpMaster = server._build_mitm_master()
    master.options.update(connection_strategy=connection_strategy)
    if addresses is not None:
        master.addons.add(addresses)
    master.addons.add(
        GateAddon(
            integration_resolver=integration_resolver,
            identity=StubResolver(
                sandbox=make_resolved_sandbox(), chat_session=session_id
            ),
            request_evaluator=evaluator or NoMatchedRequest(),
            cache_factory=cache_factory,
            proxy_instance_id="connection-test",
            credential_dispatcher=dispatcher or CredentialInjectionDispatcher([]),
            destination_policy=parse_destination_policy(f"http://{_HOST}:{api_port}"),
        )
    )
    if barrier is not None:
        master.addons.add(barrier)
    task: asyncio.Task[None] = asyncio.create_task(master.run())
    try:
        yield await wait_for_proxy_listener(master, task)
    finally:
        master.shutdown()
        await task


async def _request(address: str, proxy_port: int, upstream_port: int) -> bytes:
    reader, writer = await asyncio.open_connection(address, proxy_port)
    try:
        writer.write(
            f"GET http://{_HOST}:{upstream_port}/ HTTP/1.1\r\n"
            f"Host: {_HOST}:{upstream_port}\r\nConnection: close\r\n\r\n".encode()
        )
        await writer.drain()
        return await asyncio.wait_for(reader.read(), timeout=10)
    finally:
        writer.close()
        await writer.wait_closed()


def _dns(
    monkeypatch: pytest.MonkeyPatch,
    policy_answers: Callable[[int], tuple[str, ...]],
    connection_answers: Callable[[int], tuple[str, ...]],
) -> list[int]:
    original: Callable[..., list[_RetAddress]] = socket.getaddrinfo
    unpinned: list[int] = []

    def resolve(
        host: str | bytes | None,
        port: str | bytes | int | None,
        family: int = 0,
        type: int = 0,
        proto: int = 0,
        flags: int = 0,
    ) -> list[_RetAddress]:
        if host != _HOST:
            return original(host, port, family, type, proto, flags)
        assert isinstance(port, int)
        if proto == socket.IPPROTO_TCP:
            addresses: tuple[str, ...] = policy_answers(port)
        else:
            unpinned.append(port)
            addresses = connection_answers(port)
        answers: list[_RetAddress] = []
        for address in addresses:
            address_family: int = socket.AF_INET6 if ":" in address else socket.AF_INET
            if family in {socket.AF_UNSPEC, address_family}:
                answers.extend(
                    original(
                        address,
                        port,
                        address_family,
                        socket.SOCK_STREAM,
                        socket.IPPROTO_TCP,
                        socket.AI_NUMERICHOST,
                    )
                )
        return answers

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    return unpinned


@pytest.mark.parametrize("address", ["127.0.0.1", "::1"])
@pytest.mark.parametrize("mixed", [False, True])
def test_forbidden_dns_answers_never_reach_upstream(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, address: str, mixed: bool
) -> None:
    async def exercise() -> None:
        async with _upstream(address) as (port, requests):
            public: str = (
                "8.8.8.8" if address == "127.0.0.1" else "2606:4700:4700::1111"
            )
            answers: tuple[str, ...] = (public, address) if mixed else (address,)
            unpinned: list[int] = _dns(
                monkeypatch, lambda _port: answers, lambda _port: (address,)
            )
            # Port 1 keeps this destination outside the exact API exception.
            async with _proxy(monkeypatch, tmp_path, address, 1) as proxy_port:
                response: bytes = await _request(address, proxy_port, port)
            assert response.startswith(b"HTTP/1.1 403")
            assert requests == []
            assert unpinned == []

    asyncio.run(exercise(), loop_factory=UpstreamEventLoop)


@pytest.mark.parametrize("address", ["127.0.0.1", "::1"])
def test_rebinding_cannot_connect_to_unvalidated_upstream(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, address: str
) -> None:
    async def exercise() -> None:
        rebound: str = "::1" if address == "127.0.0.1" else "127.0.0.1"
        allowed_socket, rebound_socket = bind_same_port(address, rebound)
        async with (
            _upstream(allowed_socket) as (port, requests),
            _upstream(rebound_socket) as (_, forbidden),
        ):
            unpinned: list[int] = _dns(
                monkeypatch, lambda _port: (address,), lambda _port: (rebound,)
            )
            async with _proxy(monkeypatch, tmp_path, address, port) as proxy_port:
                response: bytes = await _request(address, proxy_port, port)
            assert response.startswith(b"HTTP/1.1 200") and response.endswith(b"ok")
            assert forbidden == []
            assert len(requests) == 1
            assert unpinned == []

    asyncio.run(exercise(), loop_factory=UpstreamEventLoop)


@pytest.mark.parametrize("address", ["127.0.0.1", "::1"])
def test_proxy_falls_back_to_second_validated_address(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, address: str
) -> None:
    async def exercise() -> None:
        refused: str = "::1" if address == "127.0.0.1" else "127.0.0.1"
        live_socket, reservation = bind_same_port(address, refused)
        async with _upstream(live_socket) as (port, requests):
            # Bound without listening so the first answer deterministically refuses TCP.
            with reservation:
                unpinned: list[int] = _dns(
                    monkeypatch,
                    lambda _port: (refused, address),
                    lambda _port: (refused,),
                )
                async with _proxy(monkeypatch, tmp_path, address, port) as proxy_port:
                    response: bytes = await _request(address, proxy_port, port)
            assert response.startswith(b"HTTP/1.1 200") and response.endswith(b"ok")
            assert len(requests) == 1
            assert unpinned == []

    asyncio.run(exercise(), loop_factory=UpstreamEventLoop)


class _ConnectionBarrier:
    def __init__(self) -> None:
        self.entered: int = 0
        self.ready: asyncio.Event = asyncio.Event()

    async def server_connect(self, data: server_hooks.ServerConnectionHookData) -> None:
        assert data.server.error is None
        self.entered += 1
        if self.entered == 2:
            self.ready.set()
        await asyncio.wait_for(self.ready.wait(), timeout=10)


class _ConnectionAddresses:
    """Give simultaneous connections distinct DNS answers before validation."""

    def __init__(self) -> None:
        self.address: ContextVar[str] = ContextVar(
            "test_dns_address", default="127.0.0.1"
        )
        self.entered: int = 0

    def server_connect(self, data: server_hooks.ServerConnectionHookData) -> None:  # noqa: ARG002
        self.address.set("127.0.0.1" if self.entered == 0 else "::1")
        self.entered += 1


@pytest.mark.parametrize("address", ["127.0.0.1", "::1"])
def test_concurrent_connections_keep_their_own_pins(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, address: str
) -> None:
    async def exercise() -> None:
        v4_socket, v6_socket = bind_same_port("127.0.0.1", "::1")
        async with (
            _upstream(v4_socket) as (v4_port, v4_requests),
            _upstream(v6_socket) as (_, v6_requests),
        ):
            addresses: _ConnectionAddresses = _ConnectionAddresses()
            unpinned: list[int] = _dns(
                monkeypatch, lambda _port: (addresses.address.get(),), lambda _port: ()
            )
            barrier: _ConnectionBarrier = _ConnectionBarrier()
            async with _proxy(
                monkeypatch, tmp_path, address, v4_port, barrier, addresses
            ) as proxy_port:
                responses: tuple[bytes, bytes] = await asyncio.gather(
                    _request(address, proxy_port, v4_port),
                    _request(address, proxy_port, v4_port),
                )
            assert barrier.entered == 2
            assert all(
                response.startswith(b"HTTP/1.1 200") and response.endswith(b"ok")
                for response in responses
            )
            assert len(v4_requests) == len(v6_requests) == 1
            assert unpinned == []

    asyncio.run(exercise(), loop_factory=UpstreamEventLoop)


@pytest.mark.parametrize("address", ["127.0.0.1", "::1"])
@pytest.mark.usefixtures("mcp_ssrf_settings")
def test_private_http_mcp_uses_pinned_addresses(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, address: str
) -> None:
    async def exercise() -> None:
        async with _upstream(address) as (port, requests):
            resolver = IntegrationResolver()
            monkeypatch.setattr(
                resolver._usable,
                "_load_targets",
                lambda _tenant: mcp_targets(
                    CraftMCPTarget(
                        server_id=1,
                        scheme="http",
                        host=_HOST,
                        port=port,
                        path_prefix="",
                    ),
                ),
            )
            monkeypatch.setattr(
                resolver._usable, "_load", lambda _tenant, _user: usable_ids(1)
            )
            unpinned = _dns(monkeypatch, lambda _port: (address,), lambda _port: ())
            async with _proxy(
                monkeypatch, tmp_path, address, 1, integration_resolver=resolver
            ) as proxy_port:
                response = await _request(address, proxy_port, port)
            assert response.startswith(b"HTTP/1.1 200")
            assert len(requests) == 1
            assert not unpinned

    with asyncio.Runner(loop_factory=UpstreamEventLoop) as runner:
        runner.run(exercise())


@pytest.mark.parametrize("address", ["127.0.0.1", "::1"])
@pytest.mark.parametrize("connection_strategy", ["eager", "lazy"])
@pytest.mark.parametrize("tls_payload", [False, True])
@pytest.mark.usefixtures("mcp_ssrf_settings")
def test_private_connect_never_forwards_raw_tcp(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    address: str,
    connection_strategy: str,
    tls_payload: bool,
) -> None:
    context, ca = make_tls_context(tmp_path, _HOST)
    monkeypatch.setattr(server, "SANDBOX_PROXY_SSL_VERIFY_UPSTREAM_TRUSTED_CA", str(ca))

    async def exercise() -> None:
        async with _upstream(address, ssl_context=context if tls_payload else None) as (
            port,
            requests,
        ):
            resolver = IntegrationResolver()
            monkeypatch.setattr(
                resolver._usable,
                "_load_targets",
                lambda _tenant: mcp_targets(
                    CraftMCPTarget(
                        server_id=1,
                        scheme="https",
                        host=_HOST,
                        port=port,
                        path_prefix="/mcp",
                    ),
                ),
            )
            monkeypatch.setattr(
                resolver._usable, "_load", lambda _tenant, _user: usable_ids(1)
            )
            _dns(monkeypatch, lambda _port: (address,), lambda _port: ())
            async with _proxy(
                monkeypatch,
                tmp_path,
                address,
                1,
                integration_resolver=resolver,
                connection_strategy=connection_strategy,
            ) as proxy_port:
                reader, writer = await asyncio.open_connection(address, proxy_port)
                try:
                    writer.write(
                        f"CONNECT {_HOST}:{port} HTTP/1.1\r\nHost: {_HOST}:{port}\r\n\r\n".encode()
                    )
                    await writer.drain()
                    response = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
                    assert response.startswith(b"HTTP/1.1 200")
                    if tls_payload:
                        client_context = ssl.create_default_context(
                            cafile=str(tmp_path / "mitm-1" / "mitmproxy-ca-cert.pem")
                        )
                        await asyncio.wait_for(
                            writer.start_tls(client_context, server_hostname=_HOST), 10
                        )
                    writer.write(b"SSH-2.0-policy-bypass\r\n\r\n")
                    await writer.drain()
                    response = await asyncio.wait_for(reader.read(), 10)
                    assert b"200 OK" not in response
                finally:
                    writer.close()
                    await writer.wait_closed()
            assert not any(requests), "Non-HTTP payload reached the private upstream"

    asyncio.run(exercise(), loop_factory=UpstreamEventLoop)


@pytest.mark.parametrize("address", ["127.0.0.1", "::1"])
@pytest.mark.parametrize("case", ["plumbing", "outside_path", "denied_tool"])
@pytest.mark.usefixtures("mcp_ssrf_settings")
def test_private_mcp_http_enforces_path_credentials_and_policy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, address: str, case: str
) -> None:
    import json
    from unittest.mock import MagicMock

    from onyx.db.enums import IntegrationKind
    from onyx.db.models import Integration, User
    from onyx.integrations.call_credentials import CallCredentials
    from onyx.integrations.kinds import mcp_server as mcp_kind
    from onyx.integrations.models import EffectivePolicy, McpEndpoint, McpServerConfig
    from onyx.sandbox_proxy import request_evaluator
    from onyx.sandbox_proxy import usable_integrations as usable
    from onyx.sandbox_proxy.resolvers import integration as integration_resolver

    async def exercise() -> None:
        async with _upstream(address) as (port, requests):
            server_url = f"http://{_HOST}:{port}/mcp"
            integration = Integration(
                id=1, kind=IntegrationKind.MCP, name="Private MCP"
            )
            user = User(id=make_resolved_sandbox().user_id)
            for module in (request_evaluator, integration_resolver, usable):
                monkeypatch.setattr(module, "get_session_with_tenant", MagicMock())
            monkeypatch.setattr(
                usable, "load_usable_integration_ids", lambda *_args: usable_ids(1)
            )
            monkeypatch.setattr(
                request_evaluator,
                "chat_session_integrations",
                lambda *_args, **_kwargs: None,
            )
            monkeypatch.setattr(
                request_evaluator,
                "list_integrations_by_ids",
                lambda *_args: [integration],
            )
            monkeypatch.setattr(mcp_kind, "list_integration_actions", lambda *_: [])
            monkeypatch.setattr(
                mcp_kind,
                "load_mcp_server_config",
                lambda *_: McpServerConfig(
                    endpoints=(
                        McpEndpoint(
                            mcp_server_id=1,
                            name="Tickets",
                            url=server_url,
                            transport=None,
                        ),
                    )
                ),
            )
            monkeypatch.setattr(
                usable, "list_mcp_server_urls", lambda *_: [(1, server_url)]
            )
            monkeypatch.setattr(usable, "list_api_apps", lambda *_: [])
            monkeypatch.setattr(
                integration_resolver, "get_integration_by_id", lambda *_: integration
            )
            monkeypatch.setattr(
                integration_resolver, "fetch_user_by_id", lambda *_args: user
            )
            session_id, command_id = uuid4(), uuid4()
            session_tag = base64.b64encode(
                f"{session_id}.{command_id.hex}.secret:x".encode()
            ).decode()
            commands = FakeCache()
            approval_cache.register_command(
                command_id, session_id, "secret", 0, commands
            )

            monkeypatch.setattr(gate, "get_session_with_tenant", MagicMock())
            monkeypatch.setattr(
                gate,
                "resolve_gate_policies",
                lambda *_args, **_kwargs: {"delete_records": EffectivePolicy.BLOCKED},
            )
            credentials = MagicMock(
                return_value=CallCredentials(
                    integration_id=1,
                    auth_method=None,
                    connection_id=None,
                    connection_user_id=None,
                    headers={"Authorization": "Bearer real-test-token"},
                )
            )
            monkeypatch.setattr(
                integration_resolver, "resolve_call_credentials", credentials
            )
            resolver = IntegrationResolver()
            _dns(monkeypatch, lambda _port: (address,), lambda _port: ())
            async with _proxy(
                monkeypatch,
                tmp_path,
                address,
                1,
                integration_resolver=resolver,
                evaluator=request_evaluator.IntegrationRequestEvaluator(),
                session_id=session_id,
                dispatcher=CredentialInjectionDispatcher([resolver]),
                cache_factory=lambda _tenant_id: commands,
            ) as proxy_port:
                reader, writer = await asyncio.open_connection(address, proxy_port)
                path = "/admin" if case == "outside_path" else "/mcp"
                body = json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call"
                        if case == "denied_tool"
                        else "initialize",
                        "params": {"name": "delete_records"},
                    }
                ).encode()
                try:
                    writer.write(
                        f"POST http://{_HOST}:{port}{path} HTTP/1.1\r\nHost: {_HOST}:{port}\r\nContent-Type: application/json\r\nProxy-Authorization: Basic {session_tag}\r\nAuthorization: Bearer placeholder\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
                        + body
                    )
                    await writer.drain()
                    response = await asyncio.wait_for(reader.read(), 10)
                finally:
                    writer.close()
                    await writer.wait_closed()
            if case == "plumbing":
                assert response.startswith(b"HTTP/1.1 200")
                assert len(requests) == 1
                assert b"Authorization: Bearer real-test-token" in requests[0]
                assert b"placeholder" not in requests[0]
                credentials.assert_called_once()
            else:
                assert response.startswith(b"HTTP/1.1 403")
                assert (
                    b"credential_error" in response
                    if case == "outside_path"
                    else b"policy_denied" in response
                )
                assert not any(requests)
                credentials.assert_not_called()

    asyncio.run(exercise(), loop_factory=UpstreamEventLoop)


@pytest.mark.parametrize("address", ["127.0.0.1", "::1"])
@pytest.mark.parametrize("connection_strategy", ["eager", "lazy"])
@pytest.mark.parametrize("use_tls", [False, True])
def test_private_mcp_keepalive_rechecks_actual_peer(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    address: str,
    connection_strategy: str,
    use_tls: bool,
    mcp_ssrf_settings: MagicMock,
) -> None:
    context, ca = make_tls_context(tmp_path, _HOST)
    monkeypatch.setattr(server, "SANDBOX_PROXY_SSL_VERIFY_UPSTREAM_TRUSTED_CA", str(ca))
    scheme = "https" if use_tls else "http"

    async def exercise() -> None:
        connections: list[list[bytes]] = []

        async def serve(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            requests: list[bytes] = []
            connections.append(requests)
            try:
                while True:
                    try:
                        request = await reader.readuntil(b"\r\n\r\n")
                    except asyncio.IncompleteReadError as exc:
                        assert not exc.partial
                        return
                    requests.append(request)
                    writer.write(
                        b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n"
                        b"Connection: keep-alive\r\n\r\nok"
                    )
                    await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        upstream = await asyncio.start_server(
            serve, address, 0, ssl=context if use_tls else None
        )
        port = upstream.sockets[0].getsockname()[1]
        resolver = IntegrationResolver()
        monkeypatch.setattr(
            resolver._usable,
            "_load_targets",
            lambda _tenant: mcp_targets(
                CraftMCPTarget(
                    server_id=1,
                    scheme=scheme,
                    host=_HOST,
                    port=port,
                    path_prefix="/mcp",
                ),
            ),
        )
        monkeypatch.setattr(
            resolver._usable, "_load", lambda _tenant, _user: usable_ids(1)
        )
        dns_answers = (address,)
        unpinned = _dns(monkeypatch, lambda _port: dns_answers, lambda _port: ())
        try:
            async with _proxy(
                monkeypatch,
                tmp_path,
                address,
                1,
                integration_resolver=resolver,
                connection_strategy=connection_strategy,
            ) as proxy_port:
                reader, writer = await asyncio.open_connection(address, proxy_port)
                try:
                    if use_tls:
                        writer.write(
                            f"CONNECT {_HOST}:{port} HTTP/1.1\r\n"
                            f"Host: {_HOST}:{port}\r\n\r\n".encode()
                        )
                        await writer.drain()
                        response = await asyncio.wait_for(
                            reader.readuntil(b"\r\n\r\n"), 10
                        )
                        assert response.startswith(b"HTTP/1.1 200")
                        client_context = ssl.create_default_context(
                            cafile=str(tmp_path / "mitm-1" / "mitmproxy-ca-cert.pem")
                        )
                        await asyncio.wait_for(
                            writer.start_tls(client_context, server_hostname=_HOST), 10
                        )

                    for index in range(3):
                        if index == 1:
                            dns_answers = ("8.8.8.8",)
                        elif index == 2:
                            mcp_ssrf_settings.ssrf_protection_level = (
                                SSRFProtectionLevel.VALIDATE_ALL
                            )
                        target = "/mcp" if use_tls else f"http://{_HOST}:{port}/mcp"
                        writer.write(
                            f"GET {target} HTTP/1.1\r\nHost: {_HOST}:{port}\r\n"
                            "Connection: keep-alive\r\n\r\n".encode()
                        )
                        await writer.drain()
                        headers = await asyncio.wait_for(
                            reader.readuntil(b"\r\n\r\n"), 10
                        )
                        length = next(
                            int(line.split(b":", 1)[1])
                            for line in headers.split(b"\r\n")
                            if line.lower().startswith(b"content-length:")
                        )
                        body = await asyncio.wait_for(reader.readexactly(length), 10)
                        if index < 2:
                            assert headers.startswith(b"HTTP/1.1 200")
                            assert body == b"ok"
                        else:
                            assert headers.startswith(b"HTTP/1.1 403")
                            assert b"destination_blocked" in body
                        assert len(connections) == 1
                        assert len(connections[0]) == min(index + 1, 2)
                finally:
                    writer.close()
                    await writer.wait_closed()
        finally:
            upstream.close()
            await upstream.wait_closed()
        assert unpinned == []

    asyncio.run(exercise(), loop_factory=UpstreamEventLoop)
