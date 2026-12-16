"""An httpx client guarded by ``SSRFGuardClient`` or ``SSRFGuardAsyncClient``
reaches public hosts and refuses private, loopback, link-local and
cluster-internal ones, including through redirects, proxies and DNS answers
that change between lookups.

A local HTTP server stands in for every host. The resolver is faked, and a
connection to any address goes to the local server."""

import asyncio
import ipaddress
import socket
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import httpcore
import httpx
import pytest
from httpcore._backends.anyio import AnyIOBackend

from onyx.utils.url import (
    OutboundSSRFParams,
    SSRFException,
    SSRFGuardAsyncClient,
    SSRFGuardClient,
)

_PUBLIC_IP = "93.184.215.14"
_PRIVATE_IP = "10.0.0.5"
_HOSTS: dict[str, str] = {
    "public.test": _PUBLIC_IP,
    "internal.test": _PRIVATE_IP,
    "jira.tools.svc.cluster.local": "10.96.0.12",
    "metadata.test": "169.254.169.254",
    "localhost": "127.0.0.1",
    "api.cluster.test": "10.100.0.1",
    "kubernetes.default.svc.cluster.local": "10.100.0.1",
}
_CLUSTER_API_IP = "10.100.0.1"
_STRICT = OutboundSSRFParams(
    allow_private_network=False,
    block_loopback_and_link_local=True,
    block_link_local_only=False,
)
_LOOPBACK_ALLOWED = OutboundSSRFParams(
    allow_private_network=True,
    block_loopback_and_link_local=False,
    block_link_local_only=True,
)


class _Server:
    def __init__(self) -> None:
        self.paths: list[str] = []
        self.host_headers: list[str | None] = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                server.paths.append(self.path)
                server.host_headers.append(self.headers.get("Host"))
                target = parse_qs(urlsplit(self.path).query).get("to")
                if target:
                    self.send_response(302)
                    self.send_header("Location", target[0])
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002, ARG002
                return

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port: int = self.httpd.server_address[1]


@pytest.fixture
def server() -> Iterator[_Server]:
    srv = _Server()
    thread = threading.Thread(target=srv.httpd.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    yield srv
    srv.httpd.shutdown()
    srv.httpd.server_close()


def _fake_getaddrinfo(host: str, port: Any, *_args: Any, **_kwargs: Any) -> list:
    ip = _HOSTS.get(host, host)
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    return [(family, socket.SOCK_STREAM, 6, "", (ip, port or 0))]


@pytest.fixture
def connected() -> Iterator[list[str]]:
    """Fake DNS; every connection goes to the local server. Yields the
    addresses the guard connected to."""
    addresses: list[str] = []
    real_sync = httpcore.SyncBackend.connect_tcp
    real_async = AnyIOBackend.connect_tcp

    def fake_sync(
        self: httpcore.SyncBackend, host: str, port: int, *args: Any, **kwargs: Any
    ) -> httpcore.NetworkStream:
        addresses.append(host)
        return real_sync(self, "127.0.0.1", port, *args, **kwargs)

    async def fake_async(
        self: AnyIOBackend, host: str, port: int, *args: Any, **kwargs: Any
    ) -> httpcore.AsyncNetworkStream:
        addresses.append(host)
        return await real_async(self, "127.0.0.1", port, *args, **kwargs)

    with (
        patch("onyx.utils.url.socket.getaddrinfo", side_effect=_fake_getaddrinfo),
        patch.object(httpcore.SyncBackend, "connect_tcp", fake_sync),
        patch.object(AnyIOBackend, "connect_tcp", fake_async),
    ):
        yield addresses


def _get(policy: OutboundSSRFParams, url: str, **kwargs: Any) -> httpx.Response:
    with SSRFGuardClient(
        policy, trust_env=False, follow_redirects=True, **kwargs
    ) as client:
        return client.get(url, timeout=5)


def _aget(policy: OutboundSSRFParams, url: str) -> httpx.Response:
    async def run() -> httpx.Response:
        async with SSRFGuardAsyncClient(
            policy, trust_env=False, follow_redirects=True
        ) as client:
            return await client.get(url, timeout=5)

    return asyncio.run(run())


_INTERNAL_TARGETS = [
    "http://127.0.0.1:{port}/ok",
    "http://[::1]:{port}/ok",
    "http://localhost:{port}/ok",
    "http://10.0.0.5:{port}/ok",
    "http://169.254.169.254/latest/meta-data/",
    "http://internal.test:{port}/ok",
    "http://jira.tools.svc.cluster.local:{port}/ok",
]


@pytest.mark.parametrize("send", [_get, _aget])
def test_a_public_host_is_reached(
    server: _Server, connected: list[str], send: Any
) -> None:
    response = send(_STRICT, f"http://public.test:{server.port}/ok")

    assert response.text == "ok"
    assert connected == [_PUBLIC_IP]


@pytest.mark.parametrize("send", [_get, _aget])
@pytest.mark.parametrize("target", _INTERNAL_TARGETS)
def test_an_internal_target_is_refused(
    server: _Server, connected: list[str], target: str, send: Any
) -> None:
    with pytest.raises(SSRFException):
        send(_STRICT, target.format(port=server.port))

    assert server.paths == []
    assert connected == []


@pytest.mark.parametrize("send", [_get, _aget])
@pytest.mark.parametrize(
    "target",
    [
        "http://127.0.0.1:{port}/ok",
        "http://internal.test:{port}/ok",
        "http://jira.tools.svc.cluster.local:{port}/ok",
        "http://169.254.169.254/latest/meta-data/",
    ],
)
def test_a_redirect_to_an_internal_target_is_refused(
    server: _Server, connected: list[str], target: str, send: Any
) -> None:
    location = target.format(port=server.port)
    start = httpx.URL(
        f"http://public.test:{server.port}/start", params={"to": location}
    )
    with pytest.raises(SSRFException):
        send(_STRICT, str(start))

    assert len(server.paths) == 1
    assert connected == [_PUBLIC_IP]


def test_the_checked_address_is_the_address_connected_to(
    server: _Server, connected: list[str]
) -> None:
    answers = iter([_PUBLIC_IP, _PRIVATE_IP])

    def rebinding_getaddrinfo(host: str, port: Any, *args: Any, **kwargs: Any) -> list:
        if host != "public.test":
            return _fake_getaddrinfo(host, port, *args, **kwargs)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (next(answers), port))]

    with patch("onyx.utils.url.socket.getaddrinfo", side_effect=rebinding_getaddrinfo):
        assert _get(_STRICT, f"http://public.test:{server.port}/ok").text == "ok"
        with pytest.raises(SSRFException):
            _get(_STRICT, f"http://public.test:{server.port}/ok")

    assert connected == [_PUBLIC_IP]


@pytest.mark.parametrize("send", [_get, _aget])
@pytest.mark.parametrize(
    "target", ["http://localhost:{port}/ok", "http://internal.test:{port}/ok"]
)
def test_loopback_and_private_hosts_are_reached_when_the_policy_allows_them(
    server: _Server, connected: list[str], target: str, send: Any
) -> None:
    response = send(_LOOPBACK_ALLOWED, target.format(port=server.port))

    assert response.text == "ok"
    assert len(connected) == 1


@pytest.mark.parametrize("send", [_get, _aget])
def test_cloud_metadata_is_refused_when_the_policy_allows_loopback(
    server: _Server, connected: list[str], send: Any
) -> None:
    with pytest.raises(SSRFException):
        send(_LOOPBACK_ALLOWED, f"http://metadata.test:{server.port}/latest/meta-data/")

    assert connected == []


@pytest.fixture
def cluster_api() -> Iterator[None]:
    with patch(
        "onyx.utils.url.CLUSTER_API_ADDRESSES",
        frozenset({ipaddress.ip_address(_CLUSTER_API_IP)}),
    ):
        yield


_CLUSTER_TARGETS = [
    "https://10.100.0.1:{port}/api/v1/namespaces",
    "http://api.cluster.test:{port}/api/v1/namespaces",
    "http://kubernetes.default.svc.cluster.local:{port}/api",
    "http://[fe80::1]:{port}/",
]


@pytest.mark.usefixtures("cluster_api")
@pytest.mark.parametrize("send", [_get, _aget])
@pytest.mark.parametrize("target", _CLUSTER_TARGETS)
def test_the_cluster_api_is_refused_when_the_policy_allows_loopback(
    server: _Server, connected: list[str], target: str, send: Any
) -> None:
    with pytest.raises(SSRFException):
        send(_LOOPBACK_ALLOWED, target.format(port=server.port))

    assert connected == []


@pytest.mark.usefixtures("cluster_api")
@pytest.mark.parametrize("send", [_get, _aget])
def test_a_redirect_to_the_cluster_api_is_refused_when_the_policy_allows_loopback(
    server: _Server, connected: list[str], send: Any
) -> None:
    start = httpx.URL(
        f"http://public.test:{server.port}/start",
        params={"to": f"http://{_CLUSTER_API_IP}:{server.port}/api"},
    )
    with pytest.raises(SSRFException):
        send(_LOOPBACK_ALLOWED, str(start))

    assert connected == [_PUBLIC_IP]


@pytest.mark.usefixtures("cluster_api")
def test_a_rebound_answer_to_the_cluster_api_is_refused(
    server: _Server, connected: list[str]
) -> None:
    answers = iter([_PUBLIC_IP, _CLUSTER_API_IP])

    def rebinding_getaddrinfo(host: str, port: Any, *args: Any, **kwargs: Any) -> list:
        if host != "public.test":
            return _fake_getaddrinfo(host, port, *args, **kwargs)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (next(answers), port))]

    with patch("onyx.utils.url.socket.getaddrinfo", side_effect=rebinding_getaddrinfo):
        assert (
            _get(_LOOPBACK_ALLOWED, f"http://public.test:{server.port}/ok").text == "ok"
        )
        with pytest.raises(SSRFException):
            _get(_LOOPBACK_ALLOWED, f"http://public.test:{server.port}/ok")

    assert connected == [_PUBLIC_IP]


@pytest.mark.usefixtures("connected")
def test_a_proxied_request_to_an_internal_host_is_refused(server: _Server) -> None:
    proxy = f"http://127.0.0.1:{server.port}"

    assert _get(_STRICT, f"http://public.test:{server.port}/ok", proxy=proxy).is_success
    with pytest.raises(SSRFException):
        _get(_STRICT, f"http://internal.test:{server.port}/ok", proxy=proxy)

    assert len(server.paths) == 1


def test_a_custom_transport_is_rejected() -> None:
    with pytest.raises(TypeError):
        SSRFGuardClient(_STRICT, transport=httpx.HTTPTransport())


@pytest.mark.usefixtures("connected")
def test_a_proxy_receives_the_checked_address_not_the_hostname(server: _Server) -> None:
    """An http request through a proxy names the checked address, so the proxy
    cannot resolve the host to another one. The Host header, a relative
    redirect and the response still name the host."""
    proxy = f"http://127.0.0.1:{server.port}"

    response = _get(
        _STRICT, f"http://public.test:{server.port}/start?to=/ok", proxy=proxy
    )

    assert response.text == "ok"
    assert server.paths == [
        f"http://{_PUBLIC_IP}:{server.port}/start?to=/ok",
        f"http://{_PUBLIC_IP}:{server.port}/ok",
    ]
    assert server.host_headers == [f"public.test:{server.port}"] * 2
    assert str(response.url) == f"http://public.test:{server.port}/ok"


@pytest.mark.usefixtures("connected")
def test_a_proxied_https_tunnel_to_an_internal_host_is_refused(server: _Server) -> None:
    with pytest.raises(SSRFException):
        _get(
            _STRICT,
            "https://internal.test/ok",
            proxy=f"http://127.0.0.1:{server.port}",
        )

    assert server.paths == []


@pytest.mark.parametrize("proxied", [False, True])
@pytest.mark.usefixtures("connected")
def test_an_unknown_host_is_a_connect_error_not_a_refusal(
    server: _Server, proxied: bool
) -> None:
    proxy = f"http://127.0.0.1:{server.port}" if proxied else None

    def unknown(host: str, *args: Any, **kwargs: Any) -> list:
        if host == "nowhere.test":
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        return _fake_getaddrinfo(host, *args, **kwargs)

    with (
        patch("onyx.utils.url.socket.getaddrinfo", side_effect=unknown),
        pytest.raises(httpx.ConnectError),
    ):
        _get(_STRICT, "http://nowhere.test/ok", proxy=proxy)

    assert server.paths == []


@pytest.mark.usefixtures("connected")
def test_an_unknown_host_is_a_connect_error_for_the_async_client() -> None:
    with (
        patch(
            "onyx.utils.url.socket.getaddrinfo",
            side_effect=socket.gaierror(socket.EAI_NONAME, "unknown"),
        ),
        pytest.raises(httpx.ConnectError),
    ):
        _aget(_STRICT, "http://nowhere.test/ok")


@pytest.mark.usefixtures("connected")
def test_a_proxy_receives_an_ipv4_address_when_the_host_has_both(
    server: _Server,
) -> None:
    """httpcore writes an IPv6 proxy target without brackets, so the IPv4
    address is sent."""

    def both(host: str, port: Any, *args: Any, **kwargs: Any) -> list:
        if host != "public.test":
            return _fake_getaddrinfo(host, port, *args, **kwargs)
        return [
            (
                socket.AF_INET6,
                socket.SOCK_STREAM,
                6,
                "",
                ("2606:4700::1111", port, 0, 0),
            ),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (_PUBLIC_IP, port)),
        ]

    with patch("onyx.utils.url.socket.getaddrinfo", side_effect=both):
        response = _get(
            _STRICT,
            f"http://public.test:{server.port}/ok",
            proxy=f"http://127.0.0.1:{server.port}",
        )

    assert response.text == "ok"
    assert server.paths == [f"http://{_PUBLIC_IP}:{server.port}/ok"]


def test_a_slow_lookup_counts_against_the_connect_timeout() -> None:
    import time

    release, finished = threading.Event(), threading.Event()

    def slow(*_args: Any, **_kwargs: Any) -> list:
        release.wait(5)
        finished.set()
        return _fake_getaddrinfo("public.test", 80)

    async def run() -> None:
        async with SSRFGuardAsyncClient(_STRICT, trust_env=False) as client:
            await client.get(
                "http://public.test/ok", timeout=httpx.Timeout(5, connect=0.2)
            )

    started = time.monotonic()
    try:
        with (
            patch("onyx.utils.url.socket.getaddrinfo", side_effect=slow),
            pytest.raises(httpx.ConnectTimeout),
        ):
            asyncio.run(run())
        elapsed = time.monotonic() - started
    finally:
        release.set()
        finished.wait(5)

    assert elapsed < 1.5


def test_every_address_shares_the_async_connect_timeout() -> None:
    import time

    import anyio

    async def blackholed(*_args: Any, **_kwargs: Any) -> httpcore.AsyncNetworkStream:
        await anyio.sleep(5)
        raise AssertionError("unreachable")

    def two(_host: str, port: Any, *_args: Any, **_kwargs: Any) -> list:
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port or 0))
            for ip in (_PUBLIC_IP, "93.184.215.15")
        ]

    async def run() -> None:
        async with SSRFGuardAsyncClient(_STRICT, trust_env=False) as client:
            await client.get(
                "http://public.test/ok", timeout=httpx.Timeout(5, connect=0.3)
            )

    started = time.monotonic()
    with (
        patch("onyx.utils.url.socket.getaddrinfo", side_effect=two),
        patch.object(AnyIOBackend, "connect_tcp", blackholed),
        pytest.raises(httpx.ConnectTimeout),
    ):
        asyncio.run(run())

    assert time.monotonic() - started < 1


def test_a_slow_proxied_lookup_counts_against_the_connect_timeout(
    server: _Server,
) -> None:
    import time

    release, finished = threading.Event(), threading.Event()

    def slow(host: str, port: Any, *args: Any, **kwargs: Any) -> list:
        if host == "public.test":
            release.wait(5)
            finished.set()
        return _fake_getaddrinfo(host, port, *args, **kwargs)

    async def run() -> None:
        async with SSRFGuardAsyncClient(
            _STRICT, trust_env=False, proxy=f"http://127.0.0.1:{server.port}"
        ) as client:
            await client.get(
                "http://public.test/ok", timeout=httpx.Timeout(5, connect=0.2)
            )

    started = time.monotonic()
    try:
        with (
            patch("onyx.utils.url.socket.getaddrinfo", side_effect=slow),
            pytest.raises(httpx.ConnectTimeout),
        ):
            asyncio.run(run())
        elapsed = time.monotonic() - started
    finally:
        release.set()
        finished.wait(5)

    assert elapsed < 1.5
    assert server.paths == []


def test_a_blackholed_address_leaves_time_for_the_next_one(server: _Server) -> None:
    import anyio

    second_ip = "93.184.215.15"
    real_async = AnyIOBackend.connect_tcp

    async def first_blackholed(
        self: AnyIOBackend, host: str, port: int, timeout: float | None, *args: Any
    ) -> httpcore.AsyncNetworkStream:
        if host == _PUBLIC_IP:
            try:
                with anyio.fail_after(timeout):
                    await anyio.sleep(5)
            except TimeoutError as e:
                raise httpcore.ConnectTimeout("blackholed") from e
        return await real_async(self, "127.0.0.1", port, timeout, *args)

    def two(_host: str, port: Any, *_args: Any, **_kwargs: Any) -> list:
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port or 0))
            for ip in (_PUBLIC_IP, second_ip)
        ]

    async def run() -> httpx.Response:
        async with SSRFGuardAsyncClient(_STRICT, trust_env=False) as client:
            return await client.get(
                f"http://public.test:{server.port}/ok",
                timeout=httpx.Timeout(5, connect=1),
            )

    with (
        patch("onyx.utils.url.socket.getaddrinfo", side_effect=two),
        patch.object(AnyIOBackend, "connect_tcp", first_blackholed),
    ):
        assert asyncio.run(run()).text == "ok"
