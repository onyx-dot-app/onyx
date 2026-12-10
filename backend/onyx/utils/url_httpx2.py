"""The SSRF-guarded async client from ``onyx.utils.url``, built on httpx2.

The MCP SDK (mcp 2.x) sends every request through an ``httpx2.AsyncClient``.
This client gives it the same guard as ``SSRFGuardAsyncClient``: each
connection, redirect hop and environment proxy request reaches only the
destinations the policy allows.
"""

import socket
import ssl
from collections.abc import Iterable
from typing import Any

import anyio
import httpcore2
import httpx2
from anyio import to_thread
from httpcore2._backends.anyio import AnyIOBackend
from httpx2._config import DEFAULT_LIMITS
from httpx2._types import CertTypes

from onyx.utils.url import (
    OutboundSSRFParams,
    _resolve_allowed,
    validate_outbound_http_url,
)


def _allowed_addresses(host: str, port: int, policy: OutboundSSRFParams) -> list[str]:
    try:
        return _resolve_allowed(host, port, policy)
    except socket.gaierror as e:
        raise httpcore2.ConnectError(f"Failed to resolve '{host}' ({e})") from e


class _SSRFGuardAsyncBackend(httpcore2.AsyncNetworkBackend):
    """Connects only to addresses ``policy`` allows, from the one resolution
    it checked. TLS runs against the request hostname, so SNI and certificate
    checks are unchanged."""

    def __init__(self, policy: OutboundSSRFParams) -> None:
        self._policy = policy
        self._backend = AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore2.SOCKET_OPTION] | None = None,
    ) -> httpcore2.AsyncNetworkStream:
        # The lookup and every address share the connect timeout. Each address
        # gets an equal share of what is left.
        deadline = None if timeout is None else anyio.current_time() + timeout
        try:
            with anyio.fail_after(timeout):
                addresses = await to_thread.run_sync(
                    _allowed_addresses,
                    host,
                    port,
                    self._policy,
                    abandon_on_cancel=True,
                )
                for index, address in enumerate(addresses):
                    share = (
                        None
                        if deadline is None
                        else (deadline - anyio.current_time())
                        / (len(addresses) - index)
                    )
                    try:
                        return await self._backend.connect_tcp(
                            address, port, share, local_address, socket_options
                        )
                    except (httpcore2.ConnectError, httpcore2.ConnectTimeout):
                        if index == len(addresses) - 1:
                            raise
                raise AssertionError("_allowed_addresses returns an address")
        except TimeoutError as e:
            raise httpcore2.ConnectTimeout(f"Connecting to '{host}' timed out") from e

    async def sleep(self, seconds: float) -> None:
        await self._backend.sleep(seconds)


def _proxied_request(
    request: httpx2.Request, policy: OutboundSSRFParams
) -> httpx2.Request:
    """See ``onyx.utils.url._proxied_request``."""
    host = request.url.host
    port = request.url.port or (443 if request.url.scheme == "https" else 80)
    try:
        addresses = _allowed_addresses(host, port, policy)
    except httpcore2.ConnectError as e:
        raise httpx2.ConnectError(str(e), request=request) from e
    ipv4 = [address for address in addresses if ":" not in address]
    if request.url.scheme == "https" or not ipv4:
        return request
    return httpx2.Request(
        request.method,
        request.url.copy_with(host=ipv4[0]),
        headers=request.headers,
        stream=request.stream,
        extensions=request.extensions,
    )


class SSRFGuardAsyncTransport(httpx2.AsyncHTTPTransport):
    """An httpx2 transport that reaches only the destinations ``policy`` allows."""

    def __init__(
        self,
        policy: OutboundSSRFParams,
        *,
        proxy: httpx2.Proxy | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(proxy=proxy, **kwargs)
        self._policy = policy
        self._proxied = proxy is not None
        if proxy is None:
            if not isinstance(self._pool, httpcore2.AsyncConnectionPool):
                raise TypeError("Expected a direct connection pool")
            self._pool._network_backend = _SSRFGuardAsyncBackend(policy)

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        validate_outbound_http_url(
            str(request.url), **self._policy._asdict(), resolve_dns=False
        )
        if self._proxied:
            connect_timeout = request.extensions.get("timeout", {}).get("connect")
            try:
                with anyio.fail_after(connect_timeout):
                    request = await to_thread.run_sync(
                        _proxied_request,
                        request,
                        self._policy,
                        abandon_on_cancel=True,
                    )
            except TimeoutError as e:
                raise httpx2.ConnectTimeout(
                    f"Resolving '{request.url.host}' timed out", request=request
                ) from e
        return await super().handle_async_request(request)


class SSRFGuardAsyncClient(httpx2.AsyncClient):
    """An httpx2 client whose requests, redirects and environment proxies
    included, reach only the destinations ``policy`` allows."""

    def __init__(self, policy: OutboundSSRFParams, **kwargs: Any) -> None:
        if "transport" in kwargs or "mounts" in kwargs:
            raise TypeError("An SSRF-guarded client builds its own transports")
        self._ssrf_policy = policy
        super().__init__(**kwargs)

    def _init_transport(
        self,
        verify: ssl.SSLContext | str | bool = True,
        cert: CertTypes | None = None,
        trust_env: bool = True,
        http1: bool = True,
        http2: bool = False,
        limits: httpx2.Limits = DEFAULT_LIMITS,
        transport: httpx2.AsyncBaseTransport | None = None,  # noqa: ARG002
    ) -> httpx2.AsyncBaseTransport:
        return SSRFGuardAsyncTransport(
            self._ssrf_policy,
            verify=verify,
            cert=cert,
            trust_env=trust_env,
            http1=http1,
            http2=http2,
            limits=limits,
        )

    def _init_proxy_transport(
        self,
        proxy: httpx2.Proxy,
        verify: ssl.SSLContext | str | bool = True,
        cert: CertTypes | None = None,
        trust_env: bool = True,
        http1: bool = True,
        http2: bool = False,
        limits: httpx2.Limits = DEFAULT_LIMITS,
    ) -> httpx2.AsyncBaseTransport:
        return SSRFGuardAsyncTransport(
            self._ssrf_policy,
            proxy=proxy,
            verify=verify,
            cert=cert,
            trust_env=trust_env,
            http1=http1,
            http2=http2,
            limits=limits,
        )
