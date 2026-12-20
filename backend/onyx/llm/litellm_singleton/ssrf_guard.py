"""Hold LiteLLM requests to an admin-configured base URL to the SSRF policy
when they connect, not only when the URL is saved. A host name can resolve to
a public address when it is saved and to an internal one later.

LiteLLM sends a request through one of three clients: an ``HTTPHandler`` that
the caller passes, the ``litellm.client_session`` that wraps OpenAI SDK
clients, or an ``HTTPHandler`` that LiteLLM builds with
``litellm.sync_transport``. Inside ``guard_litellm_requests`` all three use
``SSRFGuardClient``. Outside it they connect without the guard."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

import httpx

from onyx.server.security.models import configured_server_ssrf_params
from onyx.utils.url import SSRFGuardClient

_POLICY = configured_server_ssrf_params(allow_loopback=True)
# The OpenAI SDK limits, as LiteLLM's shared clients serve every provider.
_SHARED_LIMITS = httpx.Limits(max_connections=1000, max_keepalive_connections=100)

_guarded: ContextVar[bool] = ContextVar("litellm_ssrf_guarded", default=False)


@contextmanager
def guard_litellm_requests(enabled: bool) -> Iterator[None]:
    """When ``enabled``, LiteLLM requests made in this context connect only to
    addresses the SSRF policy allows. Redirects included."""
    token = _guarded.set(enabled or _guarded.get())
    try:
        yield
    finally:
        _guarded.reset(token)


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
    """Sends each request through ``guarded`` inside
    ``guard_litellm_requests`` and through ``plain`` outside it. Both clients
    keep environment proxies, which a client built on a given transport
    ignores."""

    def __init__(self, guarded: httpx.Client, plain: httpx.Client) -> None:
        self._guarded = guarded
        self._plain = plain

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        client = self._guarded if _guarded.get() else self._plain
        return client._transport_for_url(request.url).handle_request(request)

    def close(self) -> None:
        # Many LiteLLM clients share this transport; closing one must not
        # close it for the others.
        return


def install_litellm_ssrf_guard() -> None:
    import litellm

    kwargs: dict[str, Any] = {
        **_client_kwargs(httpx.Timeout(600.0)),
        "limits": _SHARED_LIMITS,
    }
    transport = _GuardSwitchTransport(
        SSRFGuardClient(_POLICY, **kwargs), httpx.Client(**kwargs)
    )
    # LiteLLM reads this attribute with getattr; it does not declare it.
    setattr(litellm, "sync_transport", transport)  # noqa: B010
    litellm.client_session = httpx.Client(
        transport=transport, follow_redirects=True, timeout=httpx.Timeout(600.0)
    )
