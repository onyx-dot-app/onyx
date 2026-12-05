"""Module-level proxy to the active integration HTTP client.

The default integration ``conftest.py`` builds one in-process FastAPI
``TestClient`` per test session and registers it via :func:`set_test_client`.
Directory-specific suites can install a raw ``httpx2.Client`` instead when they
need to hit an out-of-process API server. Test code imports ``client`` from this
module and calls it like a normal client:
``client.get("/foo")``, ``client.post("/foo", json=...)``, ``with
client.stream("GET", "/sse") as r: ...``.

The indirection exists because the client is created lazily by a session-scoped
fixture, after test modules have already imported and bound their ``client``
reference.
"""

from __future__ import annotations

import time
from typing import Any

import httpx2

from tests.integration.common_utils.constants import API_SERVER_URL

_CONNECT_RETRY_EXCEPTIONS = (
    httpx2.ConnectError,
    httpx2.ConnectTimeout,
    httpx2.PoolTimeout,
)
_SAFE_RETRY_EXCEPTIONS = (
    httpx2.ReadTimeout,
    httpx2.RemoteProtocolError,
)
_RETRY_STATUSES = {502, 504}
_SAFE_RETRY_METHODS = {"GET", "HEAD", "OPTIONS"}
_MAX_ATTEMPTS = 3


class RetryingTransport(httpx2.HTTPTransport):
    """httpx transport with bounded retries on transient connect errors / 502 /
    504, for out-of-process suites whose api_server is reached over a
    port-forward or proxy. Only retries idempotent (safe) methods on 5xx."""

    def __init__(self) -> None:
        # uvicorn closes the connection after an unhandled 500, but a port-forward
        # keeps the local socket open, so a pooled socket fails the next POST.
        super().__init__(limits=httpx2.Limits(max_keepalive_connections=0))

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        backoff = 0.5
        for attempt in range(_MAX_ATTEMPTS):
            last = attempt == _MAX_ATTEMPTS - 1
            try:
                response = super().handle_request(request)
            except _CONNECT_RETRY_EXCEPTIONS:
                if last:
                    raise
                time.sleep(backoff)
                backoff *= 2
                continue
            except _SAFE_RETRY_EXCEPTIONS:
                if last or request.method.upper() not in _SAFE_RETRY_METHODS:
                    raise
                time.sleep(backoff)
                backoff *= 2
                continue
            if (
                response.status_code in _RETRY_STATUSES
                and request.method.upper() in _SAFE_RETRY_METHODS
                and not last
            ):
                response.close()
                time.sleep(backoff)
                backoff *= 2
                continue
            return response
        raise AssertionError("unreachable")


# Typed as ``httpx2.Client`` so both FastAPI's ``TestClient`` and a raw
# ``httpx2.Client`` satisfy the signature.
_test_client: httpx2.Client | None = None


def set_test_client(c: httpx2.Client | None) -> None:
    global _test_client
    _test_client = c


def _require_client() -> httpx2.Client:
    if _test_client is None:
        raise RuntimeError(
            "TestClient not initialized; integration conftest must call "
            "set_test_client() before any HTTP-using fixture runs."
        )
    return _test_client


class _TestClientProxy:
    """Forwards every attribute access to the active TestClient."""

    def __getattr__(self, name: str) -> Any:
        return getattr(_require_client(), name)  # ods: ignore[getattr]


client = _TestClientProxy()


def request_status(headers: dict[str, str], route: tuple[str, str]) -> int:
    """
    Issues ``route`` (method, path) with ``headers`` and return the status code.
    """
    method, path = route
    return client.request(
        method, f"{API_SERVER_URL}{path}", headers=headers, timeout=30
    ).status_code
