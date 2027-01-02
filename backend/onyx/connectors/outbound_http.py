"""The SSRF policy of the HTTP requests connectors send to admin-configured
endpoints, such as a self-hosted server URL."""

from collections.abc import Mapping
from typing import Any

import requests
import urllib3
from requests.adapters import HTTPAdapter
from typing_extensions import override

from onyx.connectors.exceptions import exception_chain
from onyx.server.security.models import connector_ssrf_enforced
from onyx.server.security.store import get_security_settings
from onyx.utils.url import (
    HostnameResolutionError,
    OutboundSSRFParams,
    mount_ssrf_guard,
    validate_outbound_http_url,
)

# Ends a request to a source that accepts the connection and then sends nothing,
# for clients that would wait forever. It counts the silence between two reads,
# not the full request, so a slow download that goes on never reaches it.
SILENT_SOURCE_TIMEOUT_SECONDS = 10 * 60


class SilentSourceTimeoutAdapter(HTTPAdapter):
    """For the session of a client library that sends every request without a
    timeout and has no option for one."""

    @override
    def send(
        self,
        request: requests.PreparedRequest,
        stream: bool = False,
        timeout: Any = None,
        verify: bool | str = True,
        cert: Any = None,
        proxies: Mapping[str, str] | None = None,
    ) -> requests.Response:
        return super().send(
            request,
            stream=stream,
            timeout=timeout or SILENT_SOURCE_TIMEOUT_SECONDS,
            verify=verify,
            cert=cert,
            proxies=proxies,
        )


def is_silent_source_error(error: BaseException) -> bool:
    """Whether a request ended because the source did not answer in time. The next
    requests would wait as long, and skipping what this one asked for loses it: the
    next run starts after it. So the run has to fail or record the failure."""
    return any(
        isinstance(
            current, (TimeoutError, requests.Timeout, urllib3.exceptions.TimeoutError)
        )
        for current in exception_chain(error)
    )


def connector_outbound_params() -> OutboundSSRFParams:
    """At the most restrictive SSRF Protection level connectors reach only
    public hosts. At lower levels they may reach private and loopback hosts,
    which self-hosted servers often are. Cloud metadata stays blocked."""
    if connector_ssrf_enforced(get_security_settings().ssrf_protection_level):
        return OutboundSSRFParams(
            allow_private_network=False,
            block_loopback_and_link_local=True,
            block_link_local_only=False,
        )
    return OutboundSSRFParams(
        allow_private_network=True,
        block_loopback_and_link_local=False,
        block_link_local_only=True,
    )


def validate_connector_url(url: str, *, https_only: bool = False) -> None:
    """Raise ``SSRFException`` or ``ValueError`` when
    ``connector_outbound_params`` refuses ``url``. A host name that does not
    resolve passes: its requests fail with a connection error, which a later
    run can clear, not with a refusal that stops the connector. Use it only
    where every request goes through ``connector_http_session``, which checks
    the address again when it connects."""
    try:
        validate_outbound_http_url(
            url, https_only=https_only, **connector_outbound_params()._asdict()
        )
    except HostnameResolutionError:
        return


def connector_http_session(
    session: requests.Session | None = None,
) -> requests.Session:
    """``session`` (or a new one) with every request, redirects included,
    held to ``connector_outbound_params``. Pass the session of a client
    library after the library has built it."""
    return mount_ssrf_guard(session or requests.Session(), connector_outbound_params())
