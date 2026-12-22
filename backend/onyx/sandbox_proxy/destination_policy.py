"""Validate proxy destinations and pin connections to their approved addresses."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from contextvars import ContextVar
from typing import TYPE_CHECKING
from urllib.parse import SplitResult, urlsplit

from onyx.sandbox_proxy.models import DestinationPolicyConfig, IPNetwork
from onyx.sandbox_proxy.resolvers.integration import IntegrationResolver
from onyx.sandbox_proxy.sandbox_identity.models import ResolvedSandbox
from onyx.sandbox_proxy.sandbox_identity.resolution import (
    PeerAddress,
    SandboxIdentityResolver,
    source_ip,
)
from onyx.server.security.models import outbound_ssrf_params
from onyx.server.security.store import get_security_settings
from onyx.utils.logger import setup_logger
from onyx.utils.url import SSRFException, validate_outbound_http_url
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR

if TYPE_CHECKING:
    from socket import _RetAddress

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

logger = setup_logger()

_NAT64_NETWORK = ipaddress.IPv6Network("64:ff9b::/96")
_destination: ContextVar[tuple[str, int, tuple[str, ...]] | None] = ContextVar(
    "sandbox_proxy_destination", default=None
)


def _embedded_address(address: IPAddress) -> IPAddress:
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return address.ipv4_mapped
        if address in _NAT64_NETWORK:
            return ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
    return address


def parse_destination_policy(
    api_url: str, internal_cidrs: Iterable[str] = (), onyx_urls: Iterable[str] = ()
) -> DestinationPolicyConfig:
    """`onyx_urls`: public Onyx URLs, blocked on every port so a sandbox
    browser cannot sign in to Onyx as the user."""
    networks: tuple[IPNetwork, ...] = tuple(
        ipaddress.ip_network(cidr.strip(), strict=True) for cidr in internal_cidrs
    )
    parsed: SplitResult = urlsplit(api_url)
    api_port: int | None = None
    if parsed.hostname and parsed.scheme in {"http", "https"}:
        api_port = (
            parsed.port
            if parsed.port is not None
            else (443 if parsed.scheme == "https" else 80)
        )
    return DestinationPolicyConfig(
        api_host=parsed.hostname,
        api_port=api_port,
        internal_networks=networks,
        onyx_hosts=frozenset(filter(None, map(_hostname, onyx_urls))),
    )


def _hostname(value: str) -> str | None:
    """The host of a URL, Host header or bare host, as a client sends it: a
    canonical IP address or an ASCII (IDNA) name."""
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        pass
    try:
        host = urlsplit(value if "//" in value else f"//{value}").hostname
        if not host:
            return None
        try:
            return str(ipaddress.ip_address(host))
        except ValueError:
            return host.rstrip(".").encode("idna").decode()
    except ValueError:
        return None


def is_onyx_host(config: DestinationPolicyConfig, value: str | None) -> bool:
    return value is not None and _hostname(value) in config.onyx_hosts


def _resolve_addresses(host: str, port: int) -> list[IPAddress]:
    try:
        return [ipaddress.ip_address(host)]
    except ValueError:
        answers: Sequence[tuple[int, int, int, str, tuple[str | int | bytes, ...]]] = (
            socket.getaddrinfo(
                host,
                port,
                family=socket.AF_UNSPEC,
                type=socket.SOCK_STREAM,
                proto=socket.IPPROTO_TCP,
            )
        )
        return [ipaddress.ip_address(str(answer[4][0])) for answer in answers]


def _resolve_onyx_addresses(hosts: frozenset[str]) -> frozenset[IPAddress]:
    addresses: set[IPAddress] = set()
    for host in hosts:
        try:
            resolved = _resolve_addresses(host, 443)
        except (OSError, ValueError) as exc:
            logger.warning("Onyx address resolution failed host=%s: %s", host, exc)
            return frozenset()
        if not resolved:
            logger.warning(
                "Onyx address resolution returned no addresses host=%s", host
            )
            return frozenset()
        addresses.update(_embedded_address(address) for address in resolved)
    return frozenset(addresses)


class OnyxAddresses:
    """The addresses of the Onyx hosts, refreshed every `ttl_s`. A failed
    refresh keeps the last good answer, so a DNS outage does not stop egress.
    An empty result means the hosts never resolved."""

    def __init__(
        self, ttl_s: float = 30.0, timer: Callable[[], float] = time.monotonic
    ) -> None:
        self._ttl_s = ttl_s
        self._timer = timer
        self._lock = threading.Lock()
        self._entries: dict[frozenset[str], tuple[float, frozenset[IPAddress]]] = {}

    def get(self, hosts: frozenset[str]) -> frozenset[IPAddress]:
        now = self._timer()
        with self._lock:
            entry = self._entries.get(hosts)
        if entry is not None and now < entry[0]:
            return entry[1]
        resolved = _resolve_onyx_addresses(hosts)
        with self._lock:
            # A concurrent lookup may have saved addresses while this one ran.
            current = self._entries.get(hosts)
            if not resolved and current is not None:
                resolved = current[1]
            self._entries[hosts] = (now + self._ttl_s, resolved)
        return resolved


onyx_addresses = OnyxAddresses()


def is_internal(config: DestinationPolicyConfig, address: IPAddress) -> bool:
    embedded: IPAddress = _embedded_address(address)
    return (
        not address.is_global
        or not embedded.is_global
        or any(
            address in network or embedded in network
            for network in config.internal_networks
        )
    )


_NODE_ONLY_PATH_SEGMENT = "microvm"


def is_node_only_api_path(
    config: DestinationPolicyConfig,
    host: str,
    port: int,
    path_components: Iterable[str],
) -> bool:
    """True for a request to the api host's host-agent routes (`/microvm/...`).

    Only host agents call these routes; sandboxes never need them.
    """
    if config.api_host is None or host.lower() != config.api_host:
        return False
    if port != config.api_port:
        return False
    # Components are percent-decoded, so an encoded "/" can hide a segment.
    segments = "/".join(path_components).split("/")
    return any(segment.lower() == _NODE_ONLY_PATH_SEGMENT for segment in segments)


def resolve_destination(
    config: DestinationPolicyConfig,
    host: str,
    port: int,
    *,
    scheme: str = "",
    peer: PeerAddress | None = None,
    identity: SandboxIdentityResolver | None = None,
    integration_resolver: IntegrationResolver | None = None,
    upstream_addresses: tuple[str, ...] = (),
    sandbox: ResolvedSandbox | None = None,
    host_header: str | None = None,
) -> tuple[str, ...] | None:
    """Validate existing upstream addresses, or resolve DNS once for a new connection.

    Internal MCP access requires source identity, exact origin, and tenant SSRF permission.
    Missing context denies the exception. Public and Onyx destinations need no MCP lookup.
    `sandbox` is an already verified identity (signed relay connections); without
    it the identity comes from the peer IP.
    """
    host = host.strip().lower()
    if not host or not 1 <= port <= 65535:
        return None
    if is_onyx_host(config, host) or is_onyx_host(config, host_header):
        return None
    try:
        addresses = (
            [ipaddress.ip_address(ip) for ip in upstream_addresses]
            if upstream_addresses
            else _resolve_addresses(host, port)
        )
    except (OSError, ValueError) as exc:
        logger.warning(
            "Destination resolution failed host=%s port=%s: %s", host, port, exc
        )
        return None
    if not addresses:
        return None
    resolved = tuple(dict.fromkeys(str(address) for address in addresses))
    # The API host may share a load balancer with the Onyx web host.
    if host == config.api_host and port == config.api_port:
        return resolved
    if config.onyx_hosts:
        blocked = onyx_addresses.get(config.onyx_hosts)
        if not blocked or any(
            _embedded_address(address) in blocked for address in addresses
        ):
            return None
    if not any(is_internal(config, address) for address in addresses):
        return resolved

    if integration_resolver is None or scheme not in {"http", "https"}:
        return None
    if sandbox is None and identity is None:
        return None
    try:
        if sandbox is None and identity is not None:
            src_ip = source_ip(peer)
            if src_ip is None:
                return None
            sandbox = identity.resolve_sandbox(src_ip)
        if sandbox is None or not integration_resolver.allows_destination(
            sandbox, scheme, host, port
        ):
            return None
        token = CURRENT_TENANT_ID_CONTEXTVAR.set(sandbox.tenant_id)
        try:
            params = outbound_ssrf_params(
                get_security_settings(allow_fallback=False).ssrf_protection_level
            )
        finally:
            CURRENT_TENANT_ID_CONTEXTVAR.reset(token)
    except Exception:
        logger.exception("mcp_destination_error host=%s port=%s", host, port)
        return None

    if not params.allow_private_network:
        return None
    for target in (host, *(str(_embedded_address(ip)) for ip in addresses)):
        authority = f"[{target}]" if ":" in target else target
        try:
            validate_outbound_http_url(
                f"{scheme}://{authority}:{port}",
                allow_private_network=params.allow_private_network,
                block_loopback_and_link_local=params.block_loopback_and_link_local,
                block_link_local_only=params.block_link_local_only,
                resolve_dns=False,
            )
        except (SSRFException, ValueError):
            return None
    return resolved


def pin_destination(host: str, port: int, addresses: tuple[str, ...]) -> None:
    """Pin the connection in the same task as mitmproxy's server_connect hook.

    Real TLS tests guard this task-context dependency when mitmproxy changes.
    """
    if not isinstance(asyncio.get_running_loop(), UpstreamEventLoop):
        raise RuntimeError(
            "Sandbox proxy requires UpstreamEventLoop for address pinning"
        )
    _destination.set((host, port, addresses))


def clear_destination() -> None:
    _destination.set(None)


class UpstreamEventLoop(asyncio.SelectorEventLoop):
    async def getaddrinfo(
        self,
        host: str | bytes | None,
        port: str | bytes | int | None,
        *,
        family: int = 0,
        type: int = 0,
        proto: int = 0,
        flags: int = 0,
    ) -> list[_RetAddress]:
        destination: tuple[str, int, tuple[str, ...]] | None = _destination.get()
        if destination is not None:
            pinned_host, pinned_port, addresses = destination
            if (host, port) == (pinned_host, pinned_port):
                answers: list[_RetAddress] = []
                for address in addresses:
                    address_family: int = (
                        socket.AF_INET6
                        if ipaddress.ip_address(address).version == 6
                        else socket.AF_INET
                    )
                    if family not in {socket.AF_UNSPEC, address_family}:
                        continue
                    answers.extend(
                        await super().getaddrinfo(
                            address,
                            port,
                            family=family,
                            type=type,
                            proto=proto,
                            flags=flags | socket.AI_NUMERICHOST,
                        )
                    )
                return answers
        return await super().getaddrinfo(
            host, port, family=family, type=type, proto=proto, flags=flags
        )
