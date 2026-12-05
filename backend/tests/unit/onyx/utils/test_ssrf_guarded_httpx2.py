"""The httpx2 copy of the async SSRF guard (``onyx.utils.url_httpx2``), which
the MCP SDK uses, keeps the rules of ``SSRFGuardAsyncClient``: it reaches
public hosts and refuses internal ones, through redirects, proxies and DNS
answers that change between lookups, within the connect timeout.

A local HTTP server stands in for every host. The resolver is faked, and a
connection to any address goes to the local server."""

import asyncio
import socket
import threading
import time
from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import anyio
import httpcore2
import httpx2
import pytest
from httpcore2._backends.anyio import AnyIOBackend

from onyx.utils.url import OutboundSSRFParams, SSRFException
from onyx.utils.url_httpx2 import SSRFGuardAsyncClient
from tests.unit.onyx.utils.test_ssrf_guarded_httpx import (
    _INTERNAL_TARGETS,
    _LOOPBACK_ALLOWED,
    _PRIVATE_IP,
    _PUBLIC_IP,
    _STRICT,
    _fake_getaddrinfo,
    _Server,
)

_RESOLVER = "onyx.utils.url.socket.getaddrinfo"


@pytest.fixture
def server() -> Iterator[_Server]:
    srv = _Server()
    thread = threading.Thread(target=srv.httpd.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    yield srv
    srv.httpd.shutdown()
    srv.httpd.server_close()


@pytest.fixture
def connected() -> Iterator[list[str]]:
    """Fake DNS; every connection goes to the local server. Yields the
    addresses the guard connected to."""
    addresses: list[str] = []
    real_connect = AnyIOBackend.connect_tcp

    async def fake_connect(
        self: AnyIOBackend, host: str, port: int, *args: Any, **kwargs: Any
    ) -> httpcore2.AsyncNetworkStream:
        addresses.append(host)
        return await real_connect(self, "127.0.0.1", port, *args, **kwargs)

    with (
        patch(_RESOLVER, side_effect=_fake_getaddrinfo),
        patch.object(AnyIOBackend, "connect_tcp", fake_connect),
    ):
        yield addresses


def _get(policy: OutboundSSRFParams, url: str, **kwargs: Any) -> httpx2.Response:
    async def run() -> httpx2.Response:
        async with SSRFGuardAsyncClient(
            policy, trust_env=False, follow_redirects=True, **kwargs
        ) as client:
            return await client.get(url, timeout=5)

    return asyncio.run(run())


def test_a_public_host_is_reached(server: _Server, connected: list[str]) -> None:
    response = _get(_STRICT, f"http://public.test:{server.port}/ok")

    assert response.text == "ok"
    assert connected == [_PUBLIC_IP]


@pytest.mark.parametrize("target", _INTERNAL_TARGETS)
def test_an_internal_target_is_refused(
    server: _Server, connected: list[str], target: str
) -> None:
    with pytest.raises(SSRFException):
        _get(_STRICT, target.format(port=server.port))

    assert server.paths == []
    assert connected == []


@pytest.mark.parametrize(
    "target", ["http://127.0.0.1:{port}/ok", "http://169.254.169.254/latest/meta-data/"]
)
def test_a_redirect_to_an_internal_target_is_refused(
    server: _Server, connected: list[str], target: str
) -> None:
    start = httpx2.URL(
        f"http://public.test:{server.port}/start",
        params={"to": target.format(port=server.port)},
    )
    with pytest.raises(SSRFException):
        _get(_STRICT, str(start))

    assert len(server.paths) == 1
    assert connected == [_PUBLIC_IP]


def test_the_checked_address_is_the_address_connected_to(
    server: _Server, connected: list[str]
) -> None:
    answers = iter([_PUBLIC_IP, _PRIVATE_IP])

    def rebinding(host: str, port: Any, *args: Any, **kwargs: Any) -> list:
        if host != "public.test":
            return _fake_getaddrinfo(host, port, *args, **kwargs)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (next(answers), port))]

    with patch(_RESOLVER, side_effect=rebinding):
        assert _get(_STRICT, f"http://public.test:{server.port}/ok").text == "ok"
        with pytest.raises(SSRFException):
            _get(_STRICT, f"http://public.test:{server.port}/ok")

    assert connected == [_PUBLIC_IP]


def test_loopback_is_reached_only_when_the_policy_allows_it(
    server: _Server, connected: list[str]
) -> None:
    assert _get(_LOOPBACK_ALLOWED, f"http://localhost:{server.port}/ok").text == "ok"
    with pytest.raises(SSRFException):
        _get(_LOOPBACK_ALLOWED, f"http://metadata.test:{server.port}/latest/meta-data/")

    assert len(connected) == 1


@pytest.mark.usefixtures("connected")
def test_a_proxy_receives_the_checked_address_not_the_hostname(server: _Server) -> None:
    proxy = f"http://127.0.0.1:{server.port}"

    response = _get(
        _STRICT, f"http://public.test:{server.port}/start?to=/ok", proxy=proxy
    )
    with pytest.raises(SSRFException):
        _get(_STRICT, f"http://internal.test:{server.port}/ok", proxy=proxy)
    with pytest.raises(SSRFException):
        _get(_STRICT, "https://internal.test/ok", proxy=proxy)

    assert response.text == "ok"
    assert server.paths == [
        f"http://{_PUBLIC_IP}:{server.port}/start?to=/ok",
        f"http://{_PUBLIC_IP}:{server.port}/ok",
    ]
    assert server.host_headers == [f"public.test:{server.port}"] * 2


def test_a_custom_transport_is_rejected() -> None:
    with pytest.raises(TypeError):
        SSRFGuardAsyncClient(_STRICT, transport=httpx2.AsyncHTTPTransport())


@pytest.mark.usefixtures("connected")
def test_an_unknown_host_is_a_connect_error() -> None:
    with (
        patch(_RESOLVER, side_effect=socket.gaierror(socket.EAI_NONAME, "unknown")),
        pytest.raises(httpx2.ConnectError),
    ):
        _get(_STRICT, "http://nowhere.test/ok")


def test_a_slow_lookup_counts_against_the_connect_timeout() -> None:
    release, finished = threading.Event(), threading.Event()

    def slow(*_args: Any, **_kwargs: Any) -> list:
        release.wait(5)
        finished.set()
        return _fake_getaddrinfo("public.test", 80)

    async def run() -> None:
        async with SSRFGuardAsyncClient(_STRICT, trust_env=False) as client:
            await client.get(
                "http://public.test/ok", timeout=httpx2.Timeout(5, connect=0.2)
            )

    started = time.monotonic()
    try:
        with (
            patch(_RESOLVER, side_effect=slow),
            pytest.raises(httpx2.ConnectTimeout),
        ):
            asyncio.run(run())
        elapsed = time.monotonic() - started
    finally:
        release.set()
        finished.wait(5)

    assert elapsed < 1.5


def test_a_blackholed_address_leaves_time_for_the_next_one(server: _Server) -> None:
    real_connect = AnyIOBackend.connect_tcp

    async def first_blackholed(
        self: AnyIOBackend, host: str, port: int, timeout: float | None, *args: Any
    ) -> httpcore2.AsyncNetworkStream:
        if host == _PUBLIC_IP:
            try:
                with anyio.fail_after(timeout):
                    await anyio.sleep(5)
            except TimeoutError as e:
                raise httpcore2.ConnectTimeout("blackholed") from e
        return await real_connect(self, "127.0.0.1", port, timeout, *args)

    def two(_host: str, port: Any, *_args: Any, **_kwargs: Any) -> list:
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port or 0))
            for ip in (_PUBLIC_IP, "93.184.215.15")
        ]

    async def run() -> httpx2.Response:
        async with SSRFGuardAsyncClient(_STRICT, trust_env=False) as client:
            return await client.get(
                f"http://public.test:{server.port}/ok",
                timeout=httpx2.Timeout(5, connect=1),
            )

    with (
        patch(_RESOLVER, side_effect=two),
        patch.object(AnyIOBackend, "connect_tcp", first_blackholed),
    ):
        assert asyncio.run(run()).text == "ok"
