"""The SSRF policy of the HTTP requests connectors send to admin-configured
endpoints, such as a self-hosted server URL."""

import requests

from onyx.server.security.models import connector_ssrf_enforced
from onyx.server.security.store import get_security_settings
from onyx.utils.url import (
    HostnameResolutionError,
    OutboundSSRFParams,
    mount_ssrf_guard,
    validate_outbound_http_url,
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
    run can clear, not with a refusal that stops the connector. Requests sent
    through ``connector_http_session`` are checked again when they connect;
    a caller without it relies on this check alone."""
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
