"""Exercise destination pinning through mitmproxy's real TLS connection path."""

import asyncio
import runpy
import socket
import ssl
from contextlib import suppress
from pathlib import Path

import pytest
from mitmproxy import tls
from mitmproxy.proxy import server_hooks
from mitmproxy.tools.dump import DumpMaster

from onyx.configs import sandbox_configs as configs
from onyx.sandbox_proxy import server
from onyx.sandbox_proxy.addons.gate import GateAddon
from onyx.sandbox_proxy.credential_injection import CredentialInjectionDispatcher
from onyx.sandbox_proxy.destination_policy import (
    UpstreamEventLoop,
    parse_destination_policy,
)
from onyx.sandbox_proxy.resolvers.integration import IntegrationResolver
from onyx.sandbox_proxy.resolvers.mcp_matching import CraftMCPTarget
from tests.unit.sandbox_proxy.conftest import (
    NoMatchedRequest,
    RecordingCredentialResolver,
    StubResolver,
    make_resolved_sandbox,
    make_tls_context,
    mcp_targets,
    unused_cache,
    usable_ids,
    wait_for_proxy_listener,
)

_HOST: str = "upstream.test"
_ONYX_HOST: str = "onyx.test"


class _Connections:
    def __init__(self) -> None:
        self.peers: list[tuple[str, int]] = []
        self.tls_errors: list[str] = []

    def server_connected(self, data: server_hooks.ServerConnectionHookData) -> None:
        assert data.server.peername is not None
        self.peers.append(data.server.peername[:2])

    def tls_failed_server(self, data: tls.TlsData) -> None:
        assert data.conn.error is not None
        self.tls_errors.append(data.conn.error)


def _mock_dns(monkeypatch: pytest.MonkeyPatch, loopback: str) -> None:
    def resolve(
        host: str | bytes | None,
        port: str | bytes | int | None,
        family: int = 0,
        type: int = 0,
        proto: int = 0,
        flags: int = 0,
    ) -> list[tuple[int, int, int, str, tuple[str, int] | tuple[str, int, int, int]]]:
        assert host in {_HOST, _ONYX_HOST, loopback}
        assert isinstance(port, int)
        if host == _ONYX_HOST:
            return [
                (
                    socket.AF_INET,
                    socket.SOCK_STREAM,
                    socket.IPPROTO_TCP,
                    "",
                    ("192.0.2.10", port),
                )
            ]
        assert family in {socket.AF_UNSPEC, socket.AF_INET, socket.AF_INET6}
        assert type in {0, socket.SOCK_STREAM}
        assert proto in {0, socket.IPPROTO_TCP}
        assert flags in {0, socket.AI_NUMERICHOST}
        # Only the policy may resolve the hostname; TCP uses its numeric pin.
        if host == _HOST and proto != socket.IPPROTO_TCP:
            raise socket.gaierror("TCP connection bypassed the address pin")
        if loopback == "::1":
            return [
                (
                    socket.AF_INET6,
                    socket.SOCK_STREAM,
                    socket.IPPROTO_TCP,
                    "",
                    (loopback, port, 0, 0),
                )
            ]
        return [
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                (loopback, port),
            )
        ]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)


async def _send_connect(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, port: int
) -> None:
    writer.write(
        f"CONNECT {_HOST}:{port} HTTP/1.1\r\nHost: {_HOST}:{port}\r\n\r\n".encode()
    )
    await writer.drain()
    response: bytes = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10)
    assert response.startswith(b"HTTP/1.1 200")


async def _send_get(
    writer: asyncio.StreamWriter, port: int, *, keep_alive: bool
) -> None:
    connection: str = "keep-alive" if keep_alive else "close"
    writer.write(
        f"GET / HTTP/1.1\r\nHost: {_HOST}:{port}\r\n"
        f"Authorization: Bearer placeholder\r\nConnection: {connection}\r\n\r\n".encode()
    )
    await writer.drain()


async def _read_response(reader: asyncio.StreamReader) -> bytes:
    headers: bytes = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10)
    body: bytes = await asyncio.wait_for(reader.readexactly(2), timeout=10)
    return headers + body


@pytest.mark.parametrize(
    "ca_setting", ["SANDBOX_PROXY_SSL_VERIFY_UPSTREAM_TRUSTED_CA", "SSL_CERT_FILE"]
)
@pytest.mark.parametrize("connection_strategy", ["eager", "lazy"])
@pytest.mark.parametrize("mcp_destination", [False, True])
@pytest.mark.parametrize("certificate_host", [_HOST, "wrong.test"])
@pytest.mark.parametrize("loopback", ["127.0.0.1", "::1"])
@pytest.mark.usefixtures("mcp_ssrf_settings")
def test_pinned_tls_preserves_hostname_verification_and_injection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    certificate_host: str,
    ca_setting: str,
    mcp_destination: bool,
    connection_strategy: str,
    loopback: str,
) -> None:
    async def exercise() -> None:
        context: ssl.SSLContext
        upstream_ca: Path
        context, upstream_ca = make_tls_context(tmp_path, certificate_host)
        server_names: list[str | None] = []
        requests: list[bytes] = []

        def record_sni(
            _socket: ssl.SSLSocket | ssl.SSLObject,
            name: str | None,
            _context: object,
        ) -> None:
            server_names.append(name)

        context.set_servername_callback(record_sni)

        async def serve(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            try:
                while True:
                    try:
                        request: bytes = await reader.readuntil(b"\r\n\r\n")
                    except asyncio.IncompleteReadError:
                        return
                    requests.append(request)
                    close: bool = len(requests) >= 2
                    connection: bytes = b"close" if close else b"keep-alive"
                    writer.write(
                        b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: "
                        + connection
                        + b"\r\n\r\nok"
                    )
                    await writer.drain()
                    if close:
                        return
            finally:
                writer.close()
                await writer.wait_closed()

        upstream: asyncio.Server = await asyncio.start_server(
            serve, loopback, 0, ssl=context
        )
        upstream_port: int = upstream.sockets[0].getsockname()[1]

        _mock_dns(monkeypatch, loopback)
        monkeypatch.setattr(server, "SANDBOX_PROXY_LISTEN_HOST", loopback)
        monkeypatch.setattr(server, "SANDBOX_PROXY_LISTEN_PORT", 0)
        monkeypatch.setattr(server, "_MITM_CONFDIR", str(tmp_path / "mitm"))
        monkeypatch.delenv(
            "SANDBOX_PROXY_SSL_VERIFY_UPSTREAM_TRUSTED_CA", raising=False
        )
        monkeypatch.delenv("SSL_CERT_FILE", raising=False)
        monkeypatch.setenv(ca_setting, str(upstream_ca))
        loaded = runpy.run_path(configs.__file__)
        monkeypatch.setattr(
            server,
            "SANDBOX_PROXY_SSL_VERIFY_UPSTREAM_TRUSTED_CA",
            loaded["SANDBOX_PROXY_SSL_VERIFY_UPSTREAM_TRUSTED_CA"],
        )
        master: DumpMaster = server._build_mitm_master()
        master.options.update(connection_strategy=connection_strategy)
        connected: _Connections = _Connections()
        master.addons.add(connected)
        credential: RecordingCredentialResolver = RecordingCredentialResolver(
            headers={"Authorization": "Bearer injected"}
        )
        mcp_resolver = IntegrationResolver()
        monkeypatch.setattr(
            mcp_resolver._usable,
            "_load_targets",
            lambda _tenant: mcp_targets(
                CraftMCPTarget(
                    server_id=1,
                    scheme="https",
                    host=_HOST,
                    port=upstream_port,
                    path_prefix="",
                ),
            ),
        )
        monkeypatch.setattr(
            mcp_resolver._usable, "_load", lambda _tenant, _user: usable_ids(1)
        )
        master.addons.add(
            GateAddon(
                integration_resolver=mcp_resolver if mcp_destination else None,
                identity=StubResolver(sandbox=make_resolved_sandbox()),
                request_evaluator=NoMatchedRequest(),
                cache_factory=unused_cache,
                proxy_instance_id="tls-test",
                credential_dispatcher=CredentialInjectionDispatcher([credential]),
                destination_policy=parse_destination_policy(
                    "https://onyx.test"
                    if mcp_destination
                    else f"https://{_HOST}:{upstream_port}"
                ),
            )
        )
        task: asyncio.Task[None] = asyncio.create_task(master.run())
        writer: asyncio.StreamWriter | None = None
        try:
            port: int = await wait_for_proxy_listener(master, task)
            reader: asyncio.StreamReader
            reader, writer = await asyncio.open_connection(loopback, port)
            await _send_connect(reader, writer, upstream_port)
            client_context: ssl.SSLContext = ssl.create_default_context(
                cafile=str(tmp_path / "mitm" / "mitmproxy-ca-cert.pem")
            )
            responses: list[bytes] = []
            try:
                await asyncio.wait_for(
                    writer.start_tls(client_context, server_hostname=_HOST), timeout=10
                )
            except (ssl.SSLError, ConnectionError):
                if certificate_host == _HOST:
                    raise
            else:
                for index in range(2 if certificate_host == _HOST else 1):
                    await _send_get(
                        writer,
                        upstream_port,
                        keep_alive=index == 0 and certificate_host == _HOST,
                    )
                    if certificate_host != _HOST:
                        responses.append(
                            await asyncio.wait_for(reader.read(), timeout=10)
                        )
                    else:
                        responses.append(await _read_response(reader))
            assert server_names == [_HOST]
            assert connected.peers == [(loopback, upstream_port)]
            if certificate_host != _HOST:
                if responses:
                    assert responses[0].startswith(b"HTTP/1.1 502")
                assert any(
                    "hostname mismatch" in error for error in connected.tls_errors
                )
                assert not requests
                return
            assert not connected.tls_errors
            assert len(responses) == 2
            assert all(
                response.startswith(b"HTTP/1.1 200") and response.endswith(b"ok")
                for response in responses
            )
            assert len(requests) == 2
            assert all(
                b"Authorization: Bearer injected\r\n" in request
                and b"placeholder" not in request
                for request in requests
            )
            assert len(credential.resolve_calls) == 2
        finally:
            if writer is not None:
                writer.close()
                with suppress(ssl.SSLError, ConnectionError):
                    await writer.wait_closed()
            master.shutdown()
            await task
            upstream.close()
            await upstream.wait_closed()

    asyncio.run(exercise(), loop_factory=UpstreamEventLoop)


@pytest.mark.parametrize("connection_strategy", ["eager", "lazy"])
def test_an_onyx_tls_name_never_reaches_the_upstream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, connection_strategy: str
) -> None:
    """CONNECT and Host name an allowed host; only the TLS name is Onyx's.
    Onyx resolves to another address, so only the TLS name check can stop it."""
    onyx_host = _ONYX_HOST

    async def exercise() -> None:
        context, _ = make_tls_context(tmp_path, _HOST)
        server_names: list[str | None] = []
        requests: list[bytes] = []
        context.set_servername_callback(
            lambda _socket, name, _context: server_names.append(name)
        )

        async def serve(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            with suppress(asyncio.IncompleteReadError, ConnectionError):
                requests.append(await reader.readuntil(b"\r\n\r\n"))
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
                await writer.drain()
            writer.close()

        upstream = await asyncio.start_server(serve, "127.0.0.1", 0, ssl=context)
        upstream_port: int = upstream.sockets[0].getsockname()[1]
        _mock_dns(monkeypatch, "127.0.0.1")
        monkeypatch.setattr(server, "SANDBOX_PROXY_LISTEN_HOST", "127.0.0.1")
        monkeypatch.setattr(server, "SANDBOX_PROXY_LISTEN_PORT", 0)
        monkeypatch.setattr(server, "_MITM_CONFDIR", str(tmp_path / "mitm"))
        master: DumpMaster = server._build_mitm_master()
        master.options.update(
            connection_strategy=connection_strategy, ssl_insecure=True
        )
        master.addons.add(
            GateAddon(
                identity=StubResolver(sandbox=make_resolved_sandbox()),
                request_evaluator=NoMatchedRequest(),
                cache_factory=unused_cache,
                proxy_instance_id="tls-name-test",
                credential_dispatcher=CredentialInjectionDispatcher([]),
                destination_policy=parse_destination_policy(
                    f"https://{_HOST}:{upstream_port}",
                    onyx_urls=[f"https://{onyx_host}"],
                ),
            )
        )
        task: asyncio.Task[None] = asyncio.create_task(master.run())
        writer: asyncio.StreamWriter | None = None
        try:
            port = await wait_for_proxy_listener(master, task)
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            await _send_connect(reader, writer, upstream_port)
            client_context = ssl.create_default_context(
                cafile=str(tmp_path / "mitm" / "mitmproxy-ca-cert.pem")
            )
            with suppress(ssl.SSLError, ConnectionError, asyncio.TimeoutError):
                await asyncio.wait_for(
                    writer.start_tls(client_context, server_hostname=onyx_host), 10
                )
                await _send_get(writer, upstream_port, keep_alive=False)
                await asyncio.wait_for(reader.read(), timeout=10)
            assert onyx_host not in server_names
            if connection_strategy == "lazy":
                assert server_names == []
                assert requests == []
        finally:
            if writer is not None:
                writer.close()
                with suppress(ssl.SSLError, ConnectionError):
                    await writer.wait_closed()
            master.shutdown()
            await task
            upstream.close()
            await upstream.wait_closed()

    asyncio.run(exercise(), loop_factory=UpstreamEventLoop)
