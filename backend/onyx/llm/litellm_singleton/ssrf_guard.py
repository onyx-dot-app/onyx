"""Hold LiteLLM requests to an admin-configured base URL to the SSRF policy
when they connect, not only when the URL is saved. A host name can resolve to
a public address when it is saved and to an internal one later.

LiteLLM sends a request through one of three clients: an ``HTTPHandler`` that
the caller passes, the ``litellm.client_session`` that wraps OpenAI SDK
clients, or an ``HTTPHandler`` that LiteLLM builds with
``litellm.sync_transport``. Inside ``guard_litellm_requests`` all three use
``SSRFGuardClient``. Outside it they connect without the guard."""

import os
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

import httpx

from onyx.server.security.models import configured_server_ssrf_params
from onyx.utils.logger import setup_logger
from onyx.utils.url import SSRFGuardClient

logger = setup_logger()

_POLICY = configured_server_ssrf_params(allow_loopback=True)
# The OpenAI SDK limits, as LiteLLM's shared clients serve every provider.
_SHARED_LIMITS = httpx.Limits(max_connections=1000, max_keepalive_connections=100)
_SHARED_TIMEOUT = httpx.Timeout(600.0)
_BASE_URL_KWARGS = ("api_base", "base_url")

_guarded: ContextVar[bool] = ContextVar("litellm_ssrf_guarded", default=False)
_opened: ContextVar[list[httpx.Response] | None] = ContextVar(
    "litellm_opened_responses", default=None
)


@contextmanager
def guard_litellm_requests(enabled: bool) -> Iterator[None]:
    """When ``enabled``, LiteLLM requests made in this context connect only to
    addresses the SSRF policy allows. Redirects included."""
    token = _guarded.set(enabled or _guarded.get())
    try:
        yield
    finally:
        _guarded.reset(token)


@contextmanager
def collect_litellm_responses(responses: list[httpx.Response]) -> Iterator[None]:
    """Add each response that LiteLLM's shared clients open in this context to
    ``responses``. The caller passes them to ``close_litellm_responses`` when it
    stops reading.

    LiteLLM gives a sync stream no ``close``, and the stream is part of a
    reference cycle. If nobody closes the response, the garbage collector does.
    It can run on a thread that holds the lock of the connection pool, and the
    close waits for that lock. Then each later call of the pool waits forever
    (encode/httpcore#996)."""
    token = _opened.set(responses)
    try:
        yield
    finally:
        _opened.reset(token)


def close_litellm_responses(responses: list[httpx.Response]) -> None:
    """Close each response. A failed close is only logged, so the others still
    close and the caller's own error stays."""
    for response in responses:
        try:
            response.close()
        except Exception:
            logger.exception("Could not close an LLM response")


def sends_to_configured_base_url(call_kwargs: Mapping[str, Any]) -> bool:
    """Whether a LiteLLM call with ``call_kwargs`` goes to a base URL that an
    admin configured, from any source."""
    return any(call_kwargs.get(key) for key in _BASE_URL_KWARGS)


def _client_kwargs(timeout: float | httpx.Timeout) -> dict[str, Any]:
    """The settings of the client in ``HTTPHandler.create_client``."""
    import litellm
    from litellm.llms.custom_httpx.http_handler import (
        blocked_cookie_jar,
        get_default_headers,
        get_ssl_configuration,
    )

    return {
        "timeout": timeout,
        "verify": get_ssl_configuration(),
        "cert": os.getenv("SSL_CERTIFICATE", litellm.ssl_certificate),
        "headers": get_default_headers(),
        "cookies": blocked_cookie_jar(),
        "follow_redirects": True,
    }


def litellm_http_client(timeout: float, *, guarded: bool) -> httpx.Client:
    """A new client for one call's ``HTTPHandler``."""
    if guarded:
        return SSRFGuardClient(_POLICY, **_client_kwargs(timeout))
    return httpx.Client(**_client_kwargs(timeout))


class _GuardSwitchTransport(httpx.BaseTransport):
    """Sends each request through an ``SSRFGuardClient`` inside
    ``guard_litellm_requests`` and through a plain client outside it. The
    inner clients apply environment proxies and the TLS settings LiteLLM
    resolves when the request is sent. The calling client follows redirects,
    so each hop comes back through this transport."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._clients: dict[tuple[Any, ...], httpx.Client] = {}

    def _client(self, guarded: bool) -> httpx.Client:
        kwargs: dict[str, Any] = {
            **_client_kwargs(_SHARED_TIMEOUT),
            "limits": _SHARED_LIMITS,
        }
        # The policy is in the key so a test that patches ``_POLICY`` in a
        # running process gets new clients.
        key = (guarded, _POLICY, kwargs["verify"], kwargs["cert"])
        with self._lock:
            client = self._clients.get(key)
            if client is None:
                client = (
                    SSRFGuardClient(_POLICY, **kwargs)
                    if guarded
                    else httpx.Client(**kwargs)
                )
                self._clients[key] = client
        return client

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        response = self._client(_guarded.get()).send(
            request, stream=True, follow_redirects=False
        )
        opened = _opened.get()
        if opened is not None:
            opened.append(response)
        return response

    def close(self) -> None:
        # Many LiteLLM clients share this transport; closing one must not
        # close it for the others.
        return


def install_litellm_ssrf_guard() -> None:
    import litellm
    from litellm.llms.custom_httpx.http_handler import blocked_cookie_jar

    transport = _GuardSwitchTransport()
    # LiteLLM reads this attribute with getattr; it does not declare it.
    setattr(litellm, "sync_transport", transport)  # noqa: B010
    litellm.client_session = httpx.Client(
        transport=transport,
        follow_redirects=True,
        timeout=_SHARED_TIMEOUT,
        cookies=blocked_cookie_jar(),
    )
