"""A session guarded by ``mount_ssrf_guard`` reaches public hosts and refuses
private, loopback, link-local and cluster-internal ones, including through
redirects, proxies and DNS answers that change between lookups.

A local HTTP server stands in for every host. The resolver is faked, and a
connection to the fake public address goes to the local server."""

import ipaddress
import socket
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from requests.adapters import HTTPAdapter

from onyx.utils import url as url_module
from onyx.utils.url import OutboundSSRFParams, SSRFException, mount_ssrf_guard

_PUBLIC_IP = "93.184.215.14"
_PRIVATE_IP = "10.0.0.5"
_HOSTS: dict[str, str] = {
    "localhost": "127.0.0.1",
    "public.test": _PUBLIC_IP,
    "internal.test": _PRIVATE_IP,
    "jira.tools.svc.cluster.local": "10.96.0.12",
    "metadata.test": "169.254.169.254",
}
_STRICT = OutboundSSRFParams(
    allow_private_network=False,
    block_loopback_and_link_local=True,
    block_link_local_only=False,
)
_PRIVATE_ALLOWED = OutboundSSRFParams(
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
            def do_CONNECT(self) -> None:
                server.paths.append(self.path)
                self.send_error(502)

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
                self.send_header("Set-Cookie", "session=1; Domain=public.test; Path=/")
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
    thread = threading.Thread(target=srv.httpd.serve_forever, daemon=True)
    thread.start()
    yield srv
    srv.httpd.shutdown()
    srv.httpd.server_close()


def _fake_getaddrinfo(host: str, port: Any, *_args: Any, **_kwargs: Any) -> list:
    ip = _HOSTS.get(host, host)
    try:
        ipaddress.ip_address(ip)
    except ValueError:
        raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    return [(family, socket.SOCK_STREAM, 6, "", (ip, port or 0))]


@pytest.fixture
def connected() -> Iterator[list[str]]:
    """Fake DNS; a connection to any non-loopback address goes to the local
    server. Yields the addresses the guard connected to."""
    addresses: list[str] = []
    real_create_connection = url_module.create_connection

    def fake_create_connection(
        address: tuple[str, int], *args: Any, **kwargs: Any
    ) -> socket.socket:
        addresses.append(address[0])
        return real_create_connection(("127.0.0.1", address[1]), *args, **kwargs)

    with (
        patch("onyx.utils.url.socket.getaddrinfo", side_effect=_fake_getaddrinfo),
        patch("onyx.utils.url.create_connection", side_effect=fake_create_connection),
    ):
        yield addresses


def _session(policy: OutboundSSRFParams) -> requests.Session:
    session = mount_ssrf_guard(requests.Session(), policy)
    session.trust_env = False
    return session


def test_a_public_host_is_reached(server: _Server, connected: list[str]) -> None:
    response = _session(_STRICT).get(f"http://public.test:{server.port}/ok", timeout=5)

    assert response.text == "ok"
    assert connected == [_PUBLIC_IP]


@pytest.mark.parametrize(
    "target",
    [
        "http://127.0.0.1:{port}/ok",
        "http://[::1]:{port}/ok",
        "http://localhost:{port}/ok",
        "http://10.0.0.5:{port}/ok",
        "http://169.254.169.254/latest/meta-data/",
        "http://internal.test:{port}/ok",
        "http://jira.tools.svc.cluster.local:{port}/ok",
    ],
)
def test_an_internal_target_is_refused(
    server: _Server, connected: list[str], target: str
) -> None:
    with pytest.raises(SSRFException):
        _session(_STRICT).get(target.format(port=server.port), timeout=5)

    assert server.paths == []
    assert connected == []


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
    server: _Server, connected: list[str], target: str
) -> None:
    location = target.format(port=server.port)
    with pytest.raises(SSRFException):
        _session(_STRICT).get(
            f"http://public.test:{server.port}/start",
            params={"to": location},
            timeout=5,
        )

    assert len(server.paths) == 1
    assert connected == [_PUBLIC_IP]


def test_the_checked_address_is_the_address_connected_to(
    server: _Server, connected: list[str]
) -> None:
    answers = iter([_PUBLIC_IP, _PRIVATE_IP, _PRIVATE_IP])

    def rebinding_getaddrinfo(host: str, port: Any, *args: Any, **kwargs: Any) -> list:
        if host != "public.test":
            return _fake_getaddrinfo(host, port, *args, **kwargs)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (next(answers), port))]

    with patch("onyx.utils.url.socket.getaddrinfo", side_effect=rebinding_getaddrinfo):
        session = _session(_STRICT)
        assert session.get(f"http://public.test:{server.port}/ok", timeout=5).ok
        session.close()
        with pytest.raises(SSRFException):
            session.get(f"http://public.test:{server.port}/ok", timeout=5)

    assert connected == [_PUBLIC_IP]


def test_a_private_host_is_reached_when_the_policy_allows_it(
    server: _Server, connected: list[str]
) -> None:
    response = _session(_PRIVATE_ALLOWED).get(
        f"http://internal.test:{server.port}/ok", timeout=5
    )

    assert response.text == "ok"
    assert connected == [_PRIVATE_IP]


def test_cloud_metadata_is_refused_when_private_hosts_are_allowed(
    server: _Server, connected: list[str]
) -> None:
    with pytest.raises(SSRFException):
        _session(_PRIVATE_ALLOWED).get(
            f"http://metadata.test:{server.port}/latest/meta-data/", timeout=5
        )

    assert connected == []


@pytest.mark.usefixtures("connected")
def test_a_proxied_request_to_an_internal_host_is_refused(server: _Server) -> None:
    proxies = {"http": f"http://127.0.0.1:{server.port}"}
    session = _session(_STRICT)

    assert session.get(
        f"http://public.test:{server.port}/ok", proxies=proxies, timeout=5
    ).ok
    with pytest.raises(SSRFException):
        session.get(
            f"http://internal.test:{server.port}/ok", proxies=proxies, timeout=5
        )

    assert len(server.paths) == 1


@pytest.mark.usefixtures("connected")
def test_a_proxy_receives_the_checked_address_not_the_hostname(
    server: _Server,
) -> None:
    """The proxy gets the address the guard checked, so it cannot resolve the
    hostname to another one. The Host header, a relative redirect and the
    response still name the hostname, and the caller's request is unchanged."""
    session = _session(_STRICT)
    request = requests.Request(
        "GET", f"http://public.test:{server.port}/start", params={"to": "/ok"}
    ).prepare()
    original_url = request.url

    response = session.send(
        request, proxies={"http": f"http://127.0.0.1:{server.port}"}, timeout=5
    )

    assert response.text == "ok"
    assert server.paths == [
        f"http://{_PUBLIC_IP}:{server.port}/start?to=%2Fok",
        f"http://{_PUBLIC_IP}:{server.port}/ok",
    ]
    assert server.host_headers == [f"public.test:{server.port}"] * 2
    assert response.url == f"http://public.test:{server.port}/ok"
    assert response.cookies.get("session") == "1"
    assert response.history[0].url == original_url
    assert request.url == original_url
    assert "Host" not in request.headers


@pytest.mark.usefixtures("connected")
def test_a_proxied_ipv6_literal_keeps_a_bracketed_host_header(server: _Server) -> None:
    ip = "2606:4700:4700::1111"

    _session(_STRICT).get(
        f"http://[{ip}]:{server.port}/ok",
        proxies={"http": f"http://127.0.0.1:{server.port}"},
        timeout=5,
    )

    assert server.paths == [f"http://[{ip}]:{server.port}/ok"]
    assert server.host_headers == [f"[{ip}]:{server.port}"]


@pytest.mark.usefixtures("connected")
def test_an_https_proxy_tunnel_goes_to_the_checked_address(server: _Server) -> None:
    """The CONNECT target is the checked address; TLS still verifies the
    hostname."""
    session = _session(_STRICT)
    proxy = f"http://127.0.0.1:{server.port}"

    with pytest.raises(requests.exceptions.ProxyError):
        session.get("https://public.test/ok", proxies={"https": proxy}, timeout=5)

    assert server.paths == [f"{_PUBLIC_IP}:443"]
    adapter = session.get_adapter("https://public.test/ok")
    assert isinstance(adapter, HTTPAdapter)
    pool_keys = list(adapter.proxy_manager[proxy].pools.keys())
    assert [
        (key.key_host, key.key_server_hostname, key.key_assert_hostname)
        for key in pool_keys
    ] == [(_PUBLIC_IP, "public.test", "public.test")]


@pytest.mark.usefixtures("connected")
def test_a_proxy_tunnel_tries_the_next_allowed_address(server: _Server) -> None:
    """When the proxy cannot open a tunnel to one address, the next allowed
    address is tried, as a direct connection does."""
    second_ip = "93.184.215.15"
    proxy = f"http://127.0.0.1:{server.port}"

    def two_addresses(host: str, port: Any, *args: Any, **kwargs: Any) -> list:
        if host != "public.test":
            return _fake_getaddrinfo(host, port, *args, **kwargs)
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port or 0))
            for ip in (_PUBLIC_IP, second_ip)
        ]

    with (
        patch("onyx.utils.url.socket.getaddrinfo", side_effect=two_addresses),
        pytest.raises(requests.exceptions.ProxyError),
    ):
        _session(_STRICT).get(
            "https://public.test/ok", proxies={"https": proxy}, timeout=5
        )

    assert server.paths == [f"{_PUBLIC_IP}:443", f"{second_ip}:443"]


@pytest.mark.parametrize("proxied", [False, True])
@pytest.mark.parametrize("answer", ["error", "empty"])
@pytest.mark.usefixtures("connected")
def test_an_unknown_host_is_a_connection_error_not_a_refusal(
    server: _Server, proxied: bool, answer: str
) -> None:
    proxies = {"http": f"http://127.0.0.1:{server.port}"} if proxied else {}

    with (
        patch(
            "onyx.utils.url.socket.getaddrinfo",
            side_effect=None if answer == "empty" else _fake_getaddrinfo,
            return_value=[],
        ),
        pytest.raises(requests.ConnectionError),
    ):
        _session(_STRICT).get("http://nowhere.test/ok", proxies=proxies, timeout=5)

    assert server.paths == []


def test_localhost_is_reached_when_the_policy_allows_loopback(
    server: _Server, connected: list[str]
) -> None:
    response = _session(_PRIVATE_ALLOWED).get(
        f"http://localhost:{server.port}/ok", timeout=5
    )

    assert response.text == "ok"
    assert connected == ["127.0.0.1"]


def test_adapters_a_library_mounted_are_guarded_with_their_retries() -> None:
    session = requests.Session()
    session.mount("https://wiki.example.com/", HTTPAdapter(max_retries=5))

    mount_ssrf_guard(session, _STRICT)

    for url in (
        "https://wiki.example.com/rest",
        "https://other.example.com/",
        "http://x/",
    ):
        adapter = session.get_adapter(url)
        assert isinstance(adapter, url_module._SSRFGuardAdapter)
    library_adapter = session.get_adapter("https://wiki.example.com/rest")
    assert isinstance(library_adapter, HTTPAdapter)
    assert library_adapter.max_retries.total == 5


def test_guarding_a_session_twice_with_one_policy_keeps_its_adapters() -> None:
    session = mount_ssrf_guard(requests.Session(), _STRICT)
    adapter = session.get_adapter("https://wiki.example.com/")

    mount_ssrf_guard(session, _STRICT)

    assert session.get_adapter("https://wiki.example.com/") is adapter
