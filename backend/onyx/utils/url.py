import functools
import ipaddress
import os
import socket
import ssl
import sys
import threading
import unicodedata
from collections.abc import Iterable, Iterator, Mapping
from enum import Enum
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, cast
from urllib.parse import (
    parse_qs,
    parse_qsl,
    urlencode,
    urlparse,
    urlsplit,
    urlunparse,
    urlunsplit,
)

import anyio
import httpcore
import httpx
import requests
import urllib3
from anyio import to_thread
from httpcore._backends.anyio import AnyIOBackend
from httpx._config import DEFAULT_LIMITS
from httpx._types import CertTypes
from requests.adapters import HTTPAdapter
from requests.utils import select_proxy
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.exceptions import (
    ConnectTimeoutError,
    NameResolutionError,
    NewConnectionError,
)
from urllib3.util.connection import allowed_gai_family, create_connection

from onyx.utils.logger import setup_logger

if TYPE_CHECKING:
    from requests.adapters import _HostParams, _PoolKwargs

logger = setup_logger()

# Hostnames that should always be blocked
BLOCKED_HOSTNAMES = {
    "localhost",
    # Cloud metadata endpoints (defense-in-depth, IPs also blocked via _is_ip_private_or_reserved)
    "169.254.169.254",  # AWS/Azure/GCP metadata IP
    "fd00:ec2::254",  # AWS IPv6 metadata
    "metadata.azure.com",
    "metadata.google.internal",
    "metadata.gke.internal",
    "kubernetes.default",
    "kubernetes.default.svc",
    "kubernetes.default.svc.cluster.local",
}


# Always part of the targeted-block floor. The AWS IPv6 IMDS
# address is a ULA (fc00::/7), not link-local, so the class checks miss it.
_CLOUD_METADATA_NETWORKS: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = (
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("fd00:ec2::254/128"),
)


def unmap_ipv4(
    ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    """The IPv4 address inside an IPv4-mapped IPv6 address (``::ffff:a.b.c.d``),
    else ``ip_obj``. The kernel connects a mapped address to its IPv4 host."""
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped:
        return ip_obj.ipv4_mapped
    return ip_obj


def _load_cluster_api_addresses() -> frozenset[
    ipaddress.IPv4Address | ipaddress.IPv6Address
]:
    """The Kubernetes API service addresses that the kubelet sets in each pod's
    environment. Empty outside Kubernetes."""
    addresses: set[ipaddress.IPv4Address | ipaddress.IPv6Address] = set()
    for env_var in ("KUBERNETES_SERVICE_HOST", "KUBERNETES_PORT_443_TCP_ADDR"):
        raw = (os.environ.get(env_var) or "").strip().strip("[]")
        if not raw:
            continue
        try:
            addresses.add(unmap_ipv4(ipaddress.ip_address(raw)))
        except ValueError:
            logger.error("Ignoring %s=%r: not an IP address", env_var, raw)
    return frozenset(addresses)


# Always part of the targeted-block floor, at every SSRF protection level.
CLUSTER_API_ADDRESSES = _load_cluster_api_addresses()


def is_cluster_api_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return unmap_ipv4(ip_obj) in CLUSTER_API_ADDRESSES


def _normalize_hostname(hostname: str) -> str:
    return hostname.lower().rstrip(".")


def is_always_blocked_hostname(hostname: str) -> bool:
    """Cloud metadata names and the in-cluster Kubernetes API names
    (``kubernetes``, ``kubernetes.default``, ``kubernetes.default.svc`` and
    every cluster domain under it). No SSRF protection level allows them.
    ``localhost`` is not included; it follows the loopback rules."""
    name = _normalize_hostname(hostname)
    if name == "localhost":
        return False
    return (
        name in BLOCKED_HOSTNAMES
        or name in ("kubernetes", "kubernetes.default")
        or name.startswith("kubernetes.default.")
    )


def _is_blocked_hostname(hostname: str, *, loopback_allowed: bool) -> bool:
    if _normalize_hostname(hostname) == "localhost":
        return not loopback_allowed
    return is_always_blocked_hostname(hostname)


class SSRFException(Exception):
    """Exception raised when an SSRF attempt is detected."""


class HostnameResolutionError(SSRFException):
    """A host name did not resolve, so no address of it could be checked."""


class OutboundSSRFParams(NamedTuple):
    """The kwargs of ``validate_outbound_http_url`` and the guarded requests that
    say which destinations an outbound request may reach."""

    allow_private_network: bool
    block_loopback_and_link_local: bool
    block_link_local_only: bool


def _is_ip_private_or_reserved(ip_str: str) -> bool:
    """
    Check if an IP address is private, reserved, or otherwise not suitable
    for external requests.

    Uses Python's ipaddress module which handles:
    - Private addresses (10.x.x.x, 172.16-31.x.x, 192.168.x.x)
    - Loopback addresses (127.x.x.x, ::1)
    - Link-local addresses (169.254.x.x including cloud metadata IPs, fe80::/10)
    - Reserved addresses
    - Multicast addresses
    - Unspecified addresses (0.0.0.0, ::)
    - The Kubernetes API service address, which can be in a global range
    """
    try:
        ip = ipaddress.ip_address(ip_str)
        # is_global returns True only for globally routable unicast addresses
        # This excludes private, loopback, link-local, reserved, and unspecified
        # We also need to explicitly check multicast as it's not covered by is_global
        return not ip.is_global or ip.is_multicast or is_cluster_api_ip(ip)
    except ValueError:
        # If we can't parse the IP, consider it unsafe
        return True


def _is_targeted_blocked_ip(
    ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address,
    *,
    block_loopback: bool,
    block_link_local: bool,
) -> bool:
    """IP classes to reject even when private networks are allowed. Unspecified
    (0.0.0.0, ::), cloud metadata, link-local and the Kubernetes API service
    always — the kernel aliases unspecified to loopback. Loopback per flag, so
    MCP opt-ins can permit loopback while IMDS stays unreachable."""
    if ip_obj.is_unspecified:
        return True
    ip_obj = unmap_ipv4(ip_obj)
    if any(ip_obj in network for network in _CLOUD_METADATA_NETWORKS):
        return True
    if ip_obj.is_link_local or ip_obj in CLUSTER_API_ADDRESSES:
        return True
    if block_loopback and ip_obj.is_loopback:
        return True
    if block_link_local and ip_obj.is_link_local:
        return True
    return False


def _hostname_resolves_to_targeted_blocked_ip(
    hostname: str, *, block_loopback: bool, block_link_local: bool
) -> str | None:
    """Resolve ``hostname`` and return the first targeted-blocked address (see
    ``_is_targeted_blocked_ip``), keeping the floor for DNS names like
    ``imds.attacker.com`` → 169.254.169.254. None on DNS failure — the real
    request fails on its own, and a name reachable from the runtime but not the
    validation context shouldn't be spuriously rejected."""
    try:
        addr_info = socket.getaddrinfo(hostname, None)
    except socket.gaierror:
        return None

    for info in addr_info:
        ip_str = str(info[4][0])
        try:
            ip_obj = ipaddress.ip_address(ip_str)
        except ValueError:
            continue
        if _is_targeted_blocked_ip(
            ip_obj, block_loopback=block_loopback, block_link_local=block_link_local
        ):
            return ip_str
    return None


def _allowed_ips(
    hostname: str,
    addresses: list[str],
    *,
    allow_private_network: bool,
    block_loopback: bool,
    block_link_local: bool,
) -> list[str]:
    """The resolved ``addresses`` of ``hostname`` a request may connect to, in
    resolver order. Without ``allow_private_network`` one private or reserved
    address refuses the whole host. With it, only the targeted-blocked classes
    (see ``_is_targeted_blocked_ip``) are dropped."""
    unique = list(dict.fromkeys(addresses))
    if not unique:
        raise HostnameResolutionError(f"Could not resolve hostname '{hostname}'")

    if not allow_private_network:
        for ip_str in unique:
            if _is_ip_private_or_reserved(ip_str):
                raise SSRFException(
                    f"Hostname '{hostname}' resolves to internal/private IP address "
                    f"'{ip_str}'. Access to internal networks is not allowed."
                )
        return unique

    def is_blocked(ip_str: str) -> bool:
        try:
            ip_obj = ipaddress.ip_address(ip_str)
        except ValueError:
            return True
        return _is_targeted_blocked_ip(
            ip_obj, block_loopback=block_loopback, block_link_local=block_link_local
        )

    allowed = [ip_str for ip_str in unique if not is_blocked(ip_str)]
    if not allowed:
        raise SSRFException(
            f"Hostname '{hostname}' resolves only to blocked address classes."
        )
    return allowed


def _validate_and_resolve_url(url: str) -> tuple[str, str, int]:
    """
    Validate a URL for SSRF and resolve it to a safe IP address.

    Returns:
        Tuple of (validated_ip, original_hostname, port)

    Raises:
        SSRFException: If the URL could be used for SSRF attack
        ValueError: If the URL is malformed
    """
    if not url:
        raise ValueError("URL cannot be empty")

    try:
        parsed = urlparse(url)
    except Exception as e:
        raise ValueError(f"Invalid URL format: {e}")

    if parsed.scheme not in ("http", "https"):
        raise SSRFException(
            f"Invalid URL scheme '{parsed.scheme}'. Only http and https are allowed."
        )

    hostname = parsed.hostname
    if not hostname:
        raise ValueError("URL must contain a hostname")

    if _is_blocked_hostname(hostname, loopback_allowed=False):
        raise SSRFException(f"Access to hostname '{hostname}' is not allowed.")

    # Check for common SSRF bypass attempts
    # Block URLs with credentials (user:pass@host)
    if parsed.username or parsed.password:
        raise SSRFException("URLs with embedded credentials are not allowed.")

    port = parsed.port or (443 if parsed.scheme == "https" else 80)

    try:
        ip = ipaddress.ip_address(hostname)
        if _is_ip_private_or_reserved(str(ip)):
            raise SSRFException(
                f"Access to internal/private IP address '{hostname}' is not allowed."
            )
        return str(ip), hostname, port
    except ValueError:
        pass

    try:
        addr_info = socket.getaddrinfo(hostname, port)
    except socket.gaierror as e:
        logger.warning("DNS resolution failed for hostname '%s': %s", hostname, e)
        raise HostnameResolutionError(
            f"Could not resolve hostname '{hostname}': {e}"
        ) from e

    allowed = _allowed_ips(
        hostname,
        [str(info[4][0]) for info in addr_info],
        allow_private_network=False,
        block_loopback=True,
        block_link_local=True,
    )
    return allowed[0], hostname, port


def _enforce_targeted_block(
    display_host: str,
    hostname: str,
    *,
    block_loopback: bool,
    block_link_local: bool,
    resolve_dns: bool,
) -> None:
    """Reject ``hostname`` if it (or its DNS resolution) lands in a targeted-
    blocked class, used on the ``allow_private_network=True`` path. Literal IPs
    are classified directly; DNS names are resolved only when ``resolve_dns``."""
    try:
        ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address | None = (
            ipaddress.ip_address(hostname)
        )
    except ValueError:
        ip_obj = None

    if ip_obj is not None:
        if _is_targeted_blocked_ip(
            ip_obj, block_loopback=block_loopback, block_link_local=block_link_local
        ):
            raise SSRFException(
                f"Access to loopback/unspecified/link-local/cluster-internal IP "
                f"'{display_host}' is not allowed."
            )
        return

    if not resolve_dns:
        return

    blocked_ip = _hostname_resolves_to_targeted_blocked_ip(
        hostname, block_loopback=block_loopback, block_link_local=block_link_local
    )
    if blocked_ip is not None:
        raise SSRFException(
            f"Hostname '{display_host}' resolves to loopback/"
            f"unspecified/link-local/cluster-internal IP '{blocked_ip}'. Access is not allowed."
        )


def validate_outbound_http_url(
    url: str,
    *,
    allow_private_network: bool = False,
    https_only: bool = False,
    block_loopback_and_link_local: bool = False,
    block_link_local_only: bool = False,
    resolve_dns: bool = True,
) -> str:
    """Validate a URL for backend outbound HTTP calls; returns the whitespace-
    stripped URL or raises ``SSRFException``/``ValueError``.

    ``allow_private_network`` skips the private/reserved-IP guard for trusted
    networks. When it's on, ``block_loopback_and_link_local`` keeps the strict
    floor (loopback + unspecified + link-local) for LLM-controlled paths like
    ``open_url``, while ``block_link_local_only`` permits loopback but still
    blocks cloud-metadata — for MCP opt-ins where a local/sidecar server is
    legitimate. ``https_only`` rejects http://. ``resolve_dns=False`` skips the
    DNS lookup (structural + literal-IP checks only), for config-save time where
    a placeholder/transient host shouldn't block a save; fetch time still
    resolves."""
    normalized_url = url.strip()
    if not normalized_url:
        raise ValueError("URL cannot be empty")

    parsed = urlparse(normalized_url)

    if https_only:
        if parsed.scheme != "https":
            raise SSRFException(
                f"Invalid URL scheme '{parsed.scheme}'. Only https is allowed."
            )
    elif parsed.scheme not in ("http", "https"):
        raise SSRFException(
            f"Invalid URL scheme '{parsed.scheme}'. Only http and https are allowed."
        )

    if not parsed.hostname:
        raise ValueError("URL must contain a hostname")

    if parsed.username or parsed.password:
        raise SSRFException("URLs with embedded credentials are not allowed.")

    hostname = parsed.hostname.lower()
    block_loopback = block_loopback_and_link_local
    block_link_local = block_loopback_and_link_local or block_link_local_only

    # localhost names the loopback interface, so it is reachable wherever
    # loopback addresses are; the other blocked names never are.
    loopback_allowed = allow_private_network and not block_loopback
    if _is_blocked_hostname(hostname, loopback_allowed=loopback_allowed):
        raise SSRFException(f"Access to hostname '{parsed.hostname}' is not allowed.")

    if allow_private_network:
        _enforce_targeted_block(
            parsed.hostname,
            hostname,
            block_loopback=block_loopback,
            block_link_local=block_link_local,
            resolve_dns=resolve_dns,
        )
        return normalized_url

    try:
        ip_obj = ipaddress.ip_address(hostname)
    except ValueError:
        ip_obj = None

    if ip_obj is not None:
        if _is_ip_private_or_reserved(str(ip_obj)):
            raise SSRFException(
                f"Access to internal/private IP address '{parsed.hostname}' "
                "is not allowed."
            )
        return normalized_url

    # Hostname (not a literal IP); skip the DNS-resolving guard at save time.
    if resolve_dns:
        _validate_and_resolve_url(normalized_url)

    return normalized_url


MAX_REDIRECTS = 10


class _PinnedHostAdapter(HTTPAdapter):
    """Connects to a pre-validated IP while doing TLS against the real
    hostname (SNI and certificate verification), so the request cannot
    re-resolve DNS after validation (rebinding defense)."""

    def __init__(self, hostname: str, **kwargs: Any) -> None:
        self._hostname = hostname
        super().__init__(**kwargs)

    def init_poolmanager(self, *args: Any, **kwargs: Any) -> None:
        kwargs["server_hostname"] = self._hostname
        kwargs["assert_hostname"] = self._hostname
        super().init_poolmanager(*args, **kwargs)


class _NoRedirectSession(requests.Session):
    """With ``allow_redirects=False`` requests still reads the full body of a
    3xx response to build ``Response.next``, even when streaming. The caller
    follows redirects itself, so skip that read."""

    def resolve_redirects(self, *_args: Any, **_kwargs: Any) -> Iterator[Any]:
        return iter(())


def _address_url(url: str, ip: str, hostname: str, port: int) -> tuple[str, str]:
    """``url`` with ``ip`` in place of its host and without its fragment, and
    the Host header that names ``hostname``."""
    parsed = urlparse(url)
    ip_literal = f"[{ip}]" if ":" in ip else ip
    default_port = 443 if parsed.scheme == "https" else 80
    netloc = f"{ip_literal}:{port}" if port != default_port else ip_literal
    host = f"[{hostname}]" if ":" in hostname else hostname
    host_header = f"{host}:{port}" if port != default_port else host
    return (
        urlunparse(
            (parsed.scheme, netloc, parsed.path, parsed.params, parsed.query, "")
        ),
        host_header,
    )


def _pinned_request(
    method: str,
    url: str,
    validated_ip: str,
    hostname: str,
    port: int,
    headers: dict[str, str] | None,
    timeout: float | tuple[float, float],
    trust_env: bool = True,
    **kwargs: Any,
) -> requests.Response:
    """Send to the already-validated IP directly, presenting ``hostname`` for the
    Host header and (on https) SNI + certificate verification."""
    parsed = urlparse(url)
    request_url, host_header = _address_url(url, validated_ip, hostname, port)
    request_headers = headers.copy() if headers else {}
    request_headers["Host"] = host_header

    with _NoRedirectSession() as session:
        session.trust_env = trust_env
        if parsed.scheme == "https":
            session.mount("https://", _PinnedHostAdapter(hostname))
        response = session.request(
            method,
            request_url,
            headers=request_headers,
            timeout=timeout,
            allow_redirects=False,
            **kwargs,
        )
    # The request went to the IP address; callers need the URL they asked for.
    response.url = url
    return response


def _resolve_permissive_ip(
    hostname: str,
    port: int,
    *,
    block_loopback: bool,
    block_link_local: bool,
) -> str:
    """One DNS resolution for the permissive path: any address is acceptable
    except the targeted-blocked classes the caller keeps."""
    try:
        return str(ipaddress.ip_address(hostname))
    except ValueError:
        pass
    try:
        addr_info = socket.getaddrinfo(hostname, port)
    except socket.gaierror as e:
        raise HostnameResolutionError(
            f"Could not resolve hostname '{hostname}': {e}"
        ) from e
    return _allowed_ips(
        hostname,
        [str(info[4][0]) for info in addr_info],
        allow_private_network=True,
        block_loopback=block_loopback,
        block_link_local=block_link_local,
    )[0]


def ssrf_safe_request(
    url: str,
    headers: dict[str, str] | None = None,
    timeout: float | tuple[float, float] = 15,
    allow_private_network: bool = False,
    block_loopback_and_link_local: bool = True,
    block_link_local_only: bool = False,
    https_only: bool = False,
    method: str = "GET",
    **kwargs: Any,
) -> requests.Response:
    """
    Make a single request with SSRF protection (no redirect following).

    Returns the response which may be a redirect (3xx status).

    The hostname is resolved exactly once, validated, and the request is made
    directly to the validated IP (with Host/SNI set to the hostname), so a
    rebinding DNS server cannot swap the destination after validation.

    When ``allow_private_network`` is True, the private-IP guard is skipped
    so operators on trusted networks can fetch URLs that resolve to RFC1918
    addresses. ``block_loopback_and_link_local`` (default True) keeps the
    strict floor for LLM-controlled callers; admin-configured paths may lower
    it to ``block_link_local_only`` so loopback services are reachable while
    cloud-metadata stays blocked.
    """
    if https_only and urlparse(url).scheme != "https":
        raise SSRFException(
            f"Invalid URL scheme '{urlparse(url).scheme}'. Only https is allowed."
        )

    if allow_private_network:
        validate_outbound_http_url(
            url,
            allow_private_network=True,
            block_loopback_and_link_local=block_loopback_and_link_local,
            block_link_local_only=block_link_local_only,
            https_only=https_only,
        )
        parsed = urlparse(url)
        hostname = parsed.hostname or ""
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        block_loopback = block_loopback_and_link_local
        block_link_local = block_loopback_and_link_local or block_link_local_only
        validated_ip = _resolve_permissive_ip(
            hostname,
            port,
            block_loopback=block_loopback,
            block_link_local=block_link_local,
        )
        return _pinned_request(
            method, url, validated_ip, hostname, port, headers, timeout, **kwargs
        )

    # Validate and resolve the URL to get a safe IP
    validated_ip, original_hostname, port = _validate_and_resolve_url(url)
    return _pinned_request(
        method,
        url,
        validated_ip,
        original_hostname,
        port,
        headers,
        timeout,
        **kwargs,
    )


def ssrf_safe_get(
    url: str,
    headers: dict[str, str] | None = None,
    timeout: float | tuple[float, float] = 15,
    follow_redirects: bool = True,
    allow_private_network: bool = False,
    block_loopback_and_link_local: bool = True,
    block_link_local_only: bool = False,
    https_only: bool = False,
    trust_env: bool = True,
    **kwargs: Any,
) -> requests.Response:
    """
    Make a GET request with SSRF protection.

    This function resolves the hostname, validates the IP is not private/internal,
    and makes the request directly to the validated IP to prevent DNS rebinding attacks.
    Redirects are followed safely by validating each redirect URL.

    Args:
        url: The URL to fetch
        headers: Optional headers to include in the request
        timeout: Request timeout in seconds
        follow_redirects: Whether to follow redirects (each redirect URL is validated)
        allow_private_network: If True, allow URLs that resolve to private/internal
            IPs. Use only when the operator has explicitly opted in (e.g. trusted
            self-hosted deployment fetching internal docs). Scheme, credential, and
            blocked-hostname checks still apply on each hop.
        trust_env: Use environment proxies, CA bundles, and netrc credentials.
        **kwargs: Additional arguments passed to requests.get()

    Returns:
        requests.Response object

    Raises:
        SSRFException: If the URL could be used for SSRF attack
        ValueError: If the URL is malformed
        requests.RequestException: If the request fails
    """
    response = ssrf_safe_request(
        url,
        headers,
        timeout,
        allow_private_network=allow_private_network,
        block_loopback_and_link_local=block_loopback_and_link_local,
        block_link_local_only=block_link_local_only,
        https_only=https_only,
        trust_env=trust_env,
        **kwargs,
    )

    if not follow_redirects:
        return response

    redirect_count = 0
    current_url = url

    # Callers may stream; close whichever response we hold if we don't return it.
    try:
        while response.is_redirect and redirect_count < MAX_REDIRECTS:
            redirect_count += 1

            redirect_url = response.headers.get("Location")
            if not redirect_url:
                break

            if not redirect_url.startswith(("http://", "https://")):
                parsed_current = urlparse(current_url)
                if redirect_url.startswith("/"):
                    redirect_url = f"{parsed_current.scheme}://{parsed_current.netloc}{redirect_url}"
                else:
                    base_path = parsed_current.path.rsplit("/", 1)[0]
                    redirect_url = f"{parsed_current.scheme}://{parsed_current.netloc}{base_path}/{redirect_url}"

            response.close()
            current_url = redirect_url
            response = ssrf_safe_request(
                redirect_url,
                headers,
                timeout,
                allow_private_network=allow_private_network,
                block_loopback_and_link_local=block_loopback_and_link_local,
                block_link_local_only=block_link_local_only,
                https_only=https_only,
                trust_env=trust_env,
                **kwargs,
            )

        if response.is_redirect and redirect_count >= MAX_REDIRECTS:
            raise SSRFException(f"Too many redirects (max {MAX_REDIRECTS})")
    except BaseException:
        response.close()
        raise

    return response


def _resolve_allowed(host: str, port: int, policy: OutboundSSRFParams) -> list[str]:
    """The addresses of ``host`` that ``policy`` allows, in resolver order.
    Raises ``socket.gaierror`` when ``host`` does not resolve and
    ``SSRFException`` when ``policy`` refuses it."""
    addr_info = socket.getaddrinfo(host, port, allowed_gai_family(), socket.SOCK_STREAM)
    if not addr_info:
        raise socket.gaierror(socket.EAI_NONAME, f"No address for '{host}'")
    return _allowed_ips(
        host,
        [str(info[4][0]) for info in addr_info],
        allow_private_network=policy.allow_private_network,
        block_loopback=policy.block_loopback_and_link_local,
        block_link_local=policy.block_loopback_and_link_local
        or policy.block_link_local_only,
    )


def _connect_allowed(conn: HTTPConnection, policy: OutboundSSRFParams) -> socket.socket:
    """Open the socket of ``conn`` to an address ``policy`` allows. The
    addresses checked are the addresses connected to, so a DNS answer that
    changes after a check cannot move the request. Errors match urllib3's
    own ``_new_conn``, so callers see the same exceptions for an unknown or
    unreachable host."""
    try:
        addresses = _resolve_allowed(conn._dns_host, conn.port, policy)
    except socket.gaierror as e:
        raise NameResolutionError(conn.host, conn, e) from e
    last_error: OSError | None = None
    for ip_str in addresses:
        try:
            sock = create_connection(
                (ip_str, conn.port),
                conn.timeout,
                source_address=conn.source_address,
                socket_options=conn.socket_options,
            )
        except OSError as e:
            last_error = e
            continue
        sys.audit("http.client.connect", conn, conn.host, conn.port)
        return sock
    if isinstance(last_error, TimeoutError):
        raise ConnectTimeoutError(
            conn,
            f"Connection to {conn.host} timed out. (connect timeout={conn.timeout})",
        ) from last_error
    raise NewConnectionError(
        conn, f"Failed to establish a new connection: {last_error}"
    ) from last_error


@functools.cache
def _guarded_pool_classes(
    policy: OutboundSSRFParams,
) -> dict[str, type[HTTPConnectionPool]]:
    class _GuardedHTTPConnection(HTTPConnection):
        def _new_conn(self) -> socket.socket:
            return _connect_allowed(self, policy)

    class _GuardedHTTPSConnection(HTTPSConnection):
        def _new_conn(self) -> socket.socket:
            return _connect_allowed(self, policy)

    class _GuardedHTTPConnectionPool(HTTPConnectionPool):
        ConnectionCls = _GuardedHTTPConnection

    class _GuardedHTTPSConnectionPool(HTTPSConnectionPool):
        ConnectionCls = _GuardedHTTPSConnection

    return {"http": _GuardedHTTPConnectionPool, "https": _GuardedHTTPSConnectionPool}


class _ProxiedRequest(requests.PreparedRequest):
    """A copy of a request with a checked address in place of its host, for a
    proxy, which would otherwise resolve the host again.
    ``server_hostname`` is the original host, for TLS SNI and certificate
    verification."""

    server_hostname: str


class _SSRFGuardAdapter(HTTPAdapter):
    """Checks each request URL, and opens direct connections only to addresses
    the policy allows. Behind a proxy it resolves the host once and sends the
    request to an allowed address, so the proxy connects to that address.
    When the proxy cannot open a tunnel to one address, it tries the next, as
    a direct connection does."""

    __attrs__ = [*HTTPAdapter.__attrs__, "_policy"]

    def __init__(self, policy: OutboundSSRFParams, **kwargs: Any) -> None:
        self._policy = policy
        super().__init__(**kwargs)

    def init_poolmanager(self, *args: Any, **kwargs: Any) -> None:
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = dict(
            _guarded_pool_classes(self._policy)
        )

    def send(
        self,
        request: requests.PreparedRequest,
        stream: bool = False,
        timeout: Any = None,
        verify: bool | str = True,
        cert: Any = None,
        proxies: Mapping[str, str] | None = None,
    ) -> requests.Response:
        if request.url is None:
            raise ValueError("Request has no URL")
        validate_outbound_http_url(
            request.url, **self._policy._asdict(), resolve_dns=False
        )
        proxy = select_proxy(request.url, proxies)
        if proxy is None:
            return super().send(
                request,
                stream=stream,
                timeout=timeout,
                verify=verify,
                cert=cert,
                proxies=proxies,
            )

        parsed = urlparse(request.url)
        hostname = parsed.hostname or ""
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        try:
            addresses = _resolve_allowed(hostname, port, self._policy)
        except socket.gaierror as e:
            raise requests.ConnectionError(
                f"Failed to resolve '{hostname}' ({e})", request=request
            ) from e

        def send_to(address: str) -> requests.Response:
            proxied = _ProxiedRequest()
            proxied.__dict__.update(request.copy().__dict__)
            proxied.url, proxied.headers["Host"] = _address_url(
                str(request.url), address, hostname, port
            )
            proxied.server_hostname = hostname
            return HTTPAdapter.send(
                self,
                proxied,
                stream=stream,
                timeout=timeout,
                verify=verify,
                cert=cert,
                proxies={parsed.scheme: proxy},
            )

        for address in addresses[:-1]:
            try:
                response = send_to(address)
                break
            except requests.exceptions.ProxyError:
                # A failed tunnel or proxy connection sends no part of the
                # request, so the next address can take it.
                continue
        else:
            response = send_to(addresses[-1])
        response.url = request.url
        response.request = request
        return response

    def build_connection_pool_key_attributes(
        self,
        request: requests.PreparedRequest,
        verify: bool | str,
        cert: str | tuple[str, str] | None = None,
    ) -> "tuple[_HostParams, _PoolKwargs]":
        host_params, pool_kwargs = super().build_connection_pool_key_attributes(
            request, verify, cert
        )
        if isinstance(request, _ProxiedRequest) and host_params["scheme"] == "https":
            # urllib3 pool keys the requests stubs do not list.
            pool_kwargs = cast(
                "_PoolKwargs",
                {
                    **pool_kwargs,
                    "server_hostname": request.server_hostname,
                    "assert_hostname": request.server_hostname,
                },
            )
        return host_params, pool_kwargs


def mount_ssrf_guard(
    session: requests.Session, policy: OutboundSSRFParams
) -> requests.Session:
    """Make every request of ``session``, redirects included, reach only the
    destinations ``policy`` allows. Replaces each adapter the session has,
    including ones a client library mounted for its own URL prefix, and keeps
    their retry and pool settings. An adapter mounted later is not guarded, so
    call this after the library has built the session. Returns ``session``."""
    for prefix, adapter in list(session.adapters.items()):
        if isinstance(adapter, _SSRFGuardAdapter) and adapter._policy == policy:
            continue
        if not isinstance(adapter, HTTPAdapter):
            raise TypeError(f"Cannot guard the adapter {type(adapter).__name__}")
        session.mount(
            prefix,
            _SSRFGuardAdapter(
                policy,
                max_retries=adapter.max_retries,
                pool_connections=adapter._pool_connections,
                pool_maxsize=adapter._pool_maxsize,
                pool_block=adapter._pool_block,
            ),
        )
    return session


def _httpx_allowed_addresses(
    host: str, port: int, policy: OutboundSSRFParams
) -> list[str]:
    """``_resolve_allowed`` for httpx: a failed lookup raises httpcore's
    ``ConnectError``, which httpx reports as ``httpx.ConnectError`` like any
    unknown host."""
    try:
        return _resolve_allowed(host, port, policy)
    except socket.gaierror as e:
        raise httpcore.ConnectError(f"Failed to resolve '{host}' ({e})") from e


class _SSRFGuardBackend(httpcore.NetworkBackend):
    """Connects only to addresses ``policy`` allows, from the one resolution
    it checked. httpcore runs TLS against the request hostname separately, so
    SNI and certificate checks are unchanged."""

    def __init__(self, policy: OutboundSSRFParams) -> None:
        self._policy = policy
        self._backend = httpcore.SyncBackend()

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.NetworkStream:
        addresses = _httpx_allowed_addresses(host, port, self._policy)
        for address in addresses[:-1]:
            try:
                return self._backend.connect_tcp(
                    address, port, timeout, local_address, socket_options
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout):
                continue
        return self._backend.connect_tcp(
            addresses[-1], port, timeout, local_address, socket_options
        )

    def sleep(self, seconds: float) -> None:
        self._backend.sleep(seconds)


class _SSRFGuardAsyncBackend(httpcore.AsyncNetworkBackend):
    """The async ``_SSRFGuardBackend``; DNS runs in a worker thread."""

    def __init__(self, policy: OutboundSSRFParams) -> None:
        self._policy = policy
        self._backend = AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        # The lookup and every address share the connect timeout, as in
        # AnyIO's own connect_tcp. Each address gets an equal share of what
        # is left, so one that drops packets cannot spend the whole budget.
        deadline = None if timeout is None else anyio.current_time() + timeout
        try:
            with anyio.fail_after(timeout):
                addresses = await to_thread.run_sync(
                    _httpx_allowed_addresses,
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
                    except (httpcore.ConnectError, httpcore.ConnectTimeout):
                        if index == len(addresses) - 1:
                            raise
                raise AssertionError("_httpx_allowed_addresses returns an address")
        except TimeoutError as e:
            raise httpcore.ConnectTimeout(f"Connecting to '{host}' timed out") from e

    async def sleep(self, seconds: float) -> None:
        await self._backend.sleep(seconds)


def _proxied_request(
    request: httpx.Request, policy: OutboundSSRFParams
) -> httpx.Request:
    """The request to send through a proxy. An http request goes to a checked
    IPv4 address in place of its host, with the original Host header, so the
    proxy cannot resolve the host to another address. httpcore writes an IPv6
    proxy target without brackets, so a host with only IPv6 addresses keeps
    its name, as does an https tunnel, whose host TLS verifies. Either way the
    host's addresses are checked first."""
    host = request.url.host
    port = request.url.port or (443 if request.url.scheme == "https" else 80)
    try:
        addresses = _httpx_allowed_addresses(host, port, policy)
    except httpcore.ConnectError as e:
        raise httpx.ConnectError(str(e), request=request) from e
    ipv4 = [address for address in addresses if ":" not in address]
    if request.url.scheme == "https" or not ipv4:
        return request
    return httpx.Request(
        request.method,
        request.url.copy_with(host=ipv4[0]),
        headers=request.headers,
        stream=request.stream,
        extensions=request.extensions,
    )


class SSRFGuardTransport(httpx.HTTPTransport):
    """An httpx transport that reaches only the destinations ``policy`` allows.
    A direct connection goes to an address checked at connect time. Through a
    proxy it resolves the host once; see ``_proxied_request``. httpx sends
    each redirect hop through the transport, so hops are checked."""

    def __init__(
        self,
        policy: OutboundSSRFParams,
        *,
        proxy: httpx.Proxy | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(proxy=proxy, **kwargs)
        self._policy = policy
        self._proxied = proxy is not None
        if proxy is None:
            if not isinstance(self._pool, httpcore.ConnectionPool):
                raise TypeError("Expected a direct connection pool")
            self._pool._network_backend = _SSRFGuardBackend(policy)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        validate_outbound_http_url(
            str(request.url), **self._policy._asdict(), resolve_dns=False
        )
        if self._proxied:
            request = _proxied_request(request, self._policy)
        return super().handle_request(request)


class SSRFGuardAsyncTransport(httpx.AsyncHTTPTransport):
    """The async ``SSRFGuardTransport``."""

    def __init__(
        self,
        policy: OutboundSSRFParams,
        *,
        proxy: httpx.Proxy | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(proxy=proxy, **kwargs)
        self._policy = policy
        self._proxied = proxy is not None
        if proxy is None:
            if not isinstance(self._pool, httpcore.AsyncConnectionPool):
                raise TypeError("Expected a direct connection pool")
            self._pool._network_backend = _SSRFGuardAsyncBackend(policy)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        validate_outbound_http_url(
            str(request.url), **self._policy._asdict(), resolve_dns=False
        )
        if self._proxied:
            # The lookup blocks, and counts against the connect timeout.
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
                raise httpx.ConnectTimeout(
                    f"Resolving '{request.url.host}' timed out", request=request
                ) from e
        return await super().handle_async_request(request)


class SSRFGuardClient(httpx.Client):
    """An httpx client whose requests, redirects and environment proxies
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
        limits: httpx.Limits = DEFAULT_LIMITS,
        transport: httpx.BaseTransport | None = None,  # noqa: ARG002
    ) -> httpx.BaseTransport:
        return SSRFGuardTransport(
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
        proxy: httpx.Proxy,
        verify: ssl.SSLContext | str | bool = True,
        cert: CertTypes | None = None,
        trust_env: bool = True,
        http1: bool = True,
        http2: bool = False,
        limits: httpx.Limits = DEFAULT_LIMITS,
    ) -> httpx.BaseTransport:
        return SSRFGuardTransport(
            self._ssrf_policy,
            proxy=proxy,
            verify=verify,
            cert=cert,
            trust_env=trust_env,
            http1=http1,
            http2=http2,
            limits=limits,
        )


class SSRFGuardAsyncClient(httpx.AsyncClient):
    """The async ``SSRFGuardClient``."""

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
        limits: httpx.Limits = DEFAULT_LIMITS,
        transport: httpx.AsyncBaseTransport | None = None,  # noqa: ARG002
    ) -> httpx.AsyncBaseTransport:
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
        proxy: httpx.Proxy,
        verify: ssl.SSLContext | str | bool = True,
        cert: CertTypes | None = None,
        trust_env: bool = True,
        http1: bool = True,
        http2: bool = False,
        limits: httpx.Limits = DEFAULT_LIMITS,
    ) -> httpx.AsyncBaseTransport:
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


_BODY_CHUNK_BYTES = 64 * 1024


class BodyReadFailure(str, Enum):
    TOO_LARGE = "too_large"
    DEADLINE = "deadline"


class BodyReadError(Exception):
    def __init__(self, failure: BodyReadFailure) -> None:
        super().__init__(failure.value)
        self.failure = failure


class BoundedBody(NamedTuple):
    content: bytes
    # The body is longer than the limit; ``content`` holds the first part.
    truncated: bool


def read_bounded_body(
    response: requests.Response,
    *,
    max_bytes: int | None,
    deadline_seconds: float,
    truncate: bool = False,
) -> BoundedBody:
    """Read the decoded body of a streamed response. A per-read socket timeout
    lets a server that sends a few bytes at a time hold the call open, so the
    read also ends at a wall-clock deadline. A body over ``max_bytes`` raises,
    or with ``truncate`` returns its first ``max_bytes``. Raises
    ``BodyReadError`` and the read errors of urllib3."""
    declared = response.headers.get("Content-Length")
    if (
        not truncate
        and max_bytes is not None
        and declared is not None
        and declared.isdigit()
        and int(declared) > max_bytes
    ):
        raise BodyReadError(BodyReadFailure.TOO_LARGE)

    deadline_hit = threading.Event()

    def _on_deadline() -> None:
        deadline_hit.set()
        # Shutting down the read side ends a read blocked on a stalled server.
        try:
            response.raw.shutdown()
        except Exception:
            pass

    timer = threading.Timer(deadline_seconds, _on_deadline)
    timer.daemon = True
    timer.start()
    chunks: list[bytes] = []
    total = 0
    truncated = False
    try:
        # read1 returns what is available; urllib3 bounds decoded output.
        while chunk := response.raw.read1(_BODY_CHUNK_BYTES, decode_content=True):
            if deadline_hit.is_set():
                break
            if max_bytes is not None and total + len(chunk) > max_bytes:
                if not truncate:
                    raise BodyReadError(BodyReadFailure.TOO_LARGE)
                chunks.append(chunk[: max_bytes - total])
                truncated = True
                break
            total += len(chunk)
            chunks.append(chunk)
    except urllib3.exceptions.HTTPError:
        if not deadline_hit.is_set():
            raise
    finally:
        timer.cancel()
    if deadline_hit.is_set():
        raise BodyReadError(BodyReadFailure.DEADLINE)
    return BoundedBody(b"".join(chunks), truncated)


def normalize_url(url: str) -> str:
    """
    Normalize a URL by removing query parameters and fragments.
    This is used to create consistent cache keys for deduplication.

    Args:
        url: The original URL

    Returns:
        Normalized URL (scheme + netloc + path + params only)
    """
    parsed_url = urlparse(url)

    # Reconstruct the URL without query string and fragment
    normalized = urlunparse(
        (
            parsed_url.scheme,
            parsed_url.netloc,
            parsed_url.path,
            parsed_url.params,
            "",
            "",
        )
    )

    return normalized


_DEFAULT_PORTS = {"http": 80, "https": 443}
_URL_DROPPED_CHARS = str.maketrans("", "", "\t\r\n")


McpUrlProblem = Literal["variable", "credential", "invalid"]

_CREDENTIAL_QUERY_KEYS = frozenset(
    {"key", "apikey", "token", "auth", "secret", "password", "sig", "signature"}
)
_CREDENTIAL_QUERY_SUFFIXES = ("_key", "_token", "_secret", "_password")


def _is_credential_query_key(key: str) -> bool:
    key = key.lower().replace("-", "_")
    return key in _CREDENTIAL_QUERY_KEYS or key.endswith(_CREDENTIAL_QUERY_SUFFIXES)


def mcp_server_url_problem(url: str) -> McpUrlProblem | None:
    """Why an MCP server URL cannot be a match key. Each viewer of a plugin
    sees the key, so a URL with a credential (user info, or a query or
    fragment value such as ``api_key``) is refused."""
    # urlsplit drops tabs and line breaks, which can split a "${".
    if "${" in url.translate(_URL_DROPPED_CHARS):
        return "variable"
    try:
        parts = urlsplit(url.strip())
        _ = parts.port
    except ValueError:
        return "invalid"
    if parts.scheme.lower() not in _DEFAULT_PORTS or not parts.hostname:
        return "invalid"
    if "@" in parts.netloc or any(
        _is_credential_query_key(key)
        for part in (parts.query, parts.fragment)
        for key, _ in parse_qsl(part, keep_blank_values=True)
    ):
        return "credential"
    return None


def normalize_mcp_server_url(url: str) -> str | None:
    """The match key of an MCP server URL, or None when
    ``mcp_server_url_problem`` gives a problem."""
    if mcp_server_url_problem(url) is not None:
        return None
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    host = parts.hostname
    if host is None:
        raise RuntimeError("Bug: a URL without a problem has a host.")
    if ":" in host:
        host = f"[{host}]"
    port = parts.port
    if port is not None and port != _DEFAULT_PORTS[scheme]:
        host = f"{host}:{port}"
    return urlunsplit(
        # All trailing slashes go, so normalizing a normalized URL changes
        # nothing.
        (scheme, host, parts.path.rstrip("/"), parts.query, parts.fragment)
    )


# Query parameters that tag the client and do not select a server, such as
# Context7's `client=claude-code-plugin`. Others, such as a workspace, do.
_MCP_CLIENT_TAG_PARAMS = frozenset({"client"})


def mcp_server_match_key(url: str) -> str | None:
    """The normalized URL without its fragment and client tags, with the other
    query parameters sorted, so two URLs of one server match."""
    normalized = normalize_mcp_server_url(url)
    if normalized is None:
        return None
    parts = urlsplit(normalized)
    query = urlencode(
        sorted(
            (key, value)
            for key, value in parse_qsl(parts.query, keep_blank_values=True)
            if key not in _MCP_CLIENT_TAG_PARAMS
        )
    )
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))


def add_url_params(url: str, params: dict) -> str:
    """
    Add parameters to a URL, handling existing parameters properly.

    Args:
        url: The original URL
        params: Dictionary of parameters to add

    Returns:
        URL with added parameters
    """
    parsed_url = urlparse(url)

    query_params = parse_qs(parsed_url.query)

    for key, value in params.items():
        query_params[key] = [value]

    new_query = urlencode(query_params, doseq=True)

    new_url = urlunparse(
        (
            parsed_url.scheme,
            parsed_url.netloc,
            parsed_url.path,
            parsed_url.params,
            new_query,
            parsed_url.fragment,
        )
    )

    return new_url


def sanitize_next_url(next_url: str | None) -> str:
    """Validate a post-login redirect target, returning a safe value.

    Only same-origin relative paths are permitted. Anything carrying a scheme
    (e.g. ``javascript:``), a network location (``https://evil.com``), or a
    protocol-relative form (``//evil.com``, ``/\\evil.com``) falls back to
    ``"/"``. This prevents open-redirect / post-auth phishing through the OAuth
    ``next`` parameter.
    """
    if not next_url:
        return "/"

    # Leading/trailing whitespace is ignored by browsers; strip so the checks
    # below see what the browser will actually navigate to.
    next_url = next_url.strip()
    if not next_url:
        return "/"

    if unicodedata.category(next_url[0])[0] == "C":
        return "/"

    # Browsers treat backslashes as forward slashes, so normalize before the
    # checks below — otherwise tricks like "/\\evil.com" slip past as a path.
    normalized = next_url.replace("\\", "/")

    # Reject protocol-relative ("//evil.com") and Chrome's absolute "///" form.
    if not normalized.startswith("/") or normalized.startswith("//"):
        return "/"

    try:
        parsed = urlparse(normalized)
    except ValueError:
        # Malformed input (e.g. invalid IPv6 literal) — fall back to safe default.
        return "/"

    if parsed.scheme or parsed.netloc:
        return "/"

    return next_url
