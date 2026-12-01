"""The Kerberos settings of this process, for the Windows file share
connector.

The MIT Kerberos library reads its settings from files, not from the caller.
Onyx keeps one file for the process, names it in ``KRB5_CONFIG`` ahead of the
system's file, and writes each realm a credential names into it. The library
reads the files again for each new context, so a new realm needs no restart.

The file is shared by every credential in the process, so the first
credential to name a realm or a server decides its entry. A later credential
with a different KDC host or a different realm for the server is refused: it
could otherwise send another credential's sign-in to a KDC of its choice.

The library never looks for a KDC or a realm through DNS, because the network
policy cannot check a host that DNS names. Each realm entry is final, so the
system's file cannot add a KDC to it. A realm without a KDC host gets no
entry, and then works only if the system's own file names its KDC.
"""

import ipaddress
import os
import re
import tempfile
import threading
from pathlib import Path

from onyx.utils.logger import setup_logger

logger = setup_logger()

_ENV_VAR = "KRB5_CONFIG"
_SYSTEM_CONFIG = "/etc/krb5.conf"
_FILE_NAME = "krb5.conf"
# The values go into a settings file, so nothing but these characters may.
_REALM_PATTERN = re.compile(r"[A-Z0-9][A-Z0-9.-]{0,253}")
_HOST_PATTERN = re.compile(r"[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")

_lock = threading.Lock()
# Realm -> the KDC host its first credential named, in lower case. Empty for
# a credential that named none.
_kdc_hosts: dict[str, str] = {}
# Realm -> the addresses of that host that passed the network policy.
_kdcs: dict[str, set[str]] = {}
# Host -> the realm that issues tickets for it.
_host_realms: dict[str, str] = {}
_config_path: Path | None = None


def is_valid_realm(realm: str) -> bool:
    return bool(_REALM_PATTERN.fullmatch(realm))


def is_valid_host(host: str) -> bool:
    return bool(_HOST_PATTERN.fullmatch(host))


def _ip_version(host: str) -> int | None:
    """4 or 6 for an IP address, None for a name."""
    try:
        return ipaddress.ip_address(host).version
    except ValueError:
        return None


def _is_valid_address_or_host(host: str) -> bool:
    """A DNS name, or an IP address without a scope. A scope (``%eth0``)
    names an interface of this host, which the network policy cannot check."""
    if "%" in host:
        return False
    return _ip_version(host) is not None or is_valid_host(host)


def _kdc_entry(address: str) -> str:
    # The settings file writes an IPv6 address in brackets, because a colon
    # also comes before a port.
    return f"[{address}]" if _ip_version(address) == 6 else address


def _render(kdcs: dict[str, set[str]], host_realms: dict[str, str]) -> str:
    lines: list[str] = [
        "[libdefaults]",
        # The name an admin entered is the name in the service ticket.
        "    dns_canonicalize_hostname = false",
        "    rdns = false",
        # A host that DNS names would skip the network policy.
        "    dns_lookup_kdc = false",
        "    dns_lookup_realm = false",
        # UDP answers that are too large fail behind some firewalls.
        "    udp_preference_limit = 1",
        "",
        "[realms]",
    ]
    for realm in sorted(kdcs):
        lines.append(f"    {realm} = {{")
        lines.extend(f"        kdc = {_kdc_entry(kdc)}" for kdc in sorted(kdcs[realm]))
        # The '*' makes the realm final: a later file, such as the system's,
        # cannot add a KDC that then gets the password-derived sign-in.
        lines.append("    }*")
    lines.extend(["", "[domain_realm]"])
    lines.extend(f"    {host} = {realm}" for host, realm in sorted(host_realms.items()))
    return "\n".join(lines) + "\n"


class KerberosConflictError(ValueError):
    """Another credential in this process already set a different value."""


def register_realm(
    realm: str,
    kdc_host: str | None,
    kdc_addresses: list[str],
    service_hosts: list[str],
) -> None:
    """Makes the realm usable in this process. ``kdc_addresses`` are the
    addresses of ``kdc_host`` that passed the network policy: the file holds
    them, not the name, so the library connects to what was checked.
    ``service_hosts`` are the servers whose tickets the realm issues, which
    matters when a server's DNS domain differs from the realm's name."""
    global _config_path  # noqa: PLW0603 - one settings file per process
    if not is_valid_realm(realm):
        raise ValueError("The Kerberos realm holds a character that is not allowed.")
    hosts: list[str] = [host.lower() for host in service_hosts if host]
    for host in [*hosts, *kdc_addresses, *([kdc_host] if kdc_host else [])]:
        if not _is_valid_address_or_host(host):
            raise ValueError(
                "A Kerberos host name holds a character that is not allowed."
            )
    with _lock:
        # A realm's first credential decides, also when it names no KDC host
        # and relies on the system's file. Without this, a later credential
        # could give that realm a KDC of its choice.
        known_kdc: str | None = _kdc_hosts.get(realm)
        requested_kdc: str = (kdc_host or "").lower()
        if known_kdc is not None and known_kdc != requested_kdc:
            raise KerberosConflictError(
                f"Another credential uses "
                f"{f"the KDC '{known_kdc}'" if known_kdc else 'no KDC host'} for "
                f"the realm {realm}. Use the same value, or restart Onyx to "
                "change it."
            )
        for host in hosts:
            known_realm: str | None = _host_realms.get(host)
            if known_realm is not None and known_realm != realm:
                raise KerberosConflictError(
                    f"Another credential uses the realm {known_realm} for the "
                    f"server '{host}'. Use the same realm, or restart Onyx to "
                    "change it."
                )
        # The new state is kept only after the file holds it. A failed write
        # then leaves nothing that would skip the write on the next call.
        kdcs: dict[str, set[str]] = {
            name: set(addresses) for name, addresses in _kdcs.items()
        }
        host_realms: dict[str, str] = dict(_host_realms)
        if kdc_host:
            kdcs.setdefault(realm, set()).update(kdc_addresses)
        for host in hosts:
            host_realms.setdefault(host, realm)
        if _config_path is None or kdcs != _kdcs or host_realms != _host_realms:
            path: Path = _config_path or (
                Path(tempfile.mkdtemp(prefix="onyx-krb5-")) / _FILE_NAME
            )
            # A reader never sees half a file.
            temporary: Path = path.with_suffix(".tmp")
            temporary.write_text(_render(kdcs, host_realms))
            temporary.replace(path)
            _kdcs.clear()
            _kdcs.update(kdcs)
            _host_realms.clear()
            _host_realms.update(host_realms)
            _config_path = path
        _kdc_hosts.setdefault(realm, requested_kdc)
        own: str = str(_config_path)
        current: str = os.environ.get(_ENV_VAR, "")
        if own not in current.split(":"):
            # The first file wins where two files set one value.
            os.environ[_ENV_VAR] = f"{own}:{current or _SYSTEM_CONFIG}"
            logger.info("Kerberos settings for this process are in %s", own)
