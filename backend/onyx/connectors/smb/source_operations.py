"""Windows file share gateway: every SMB, LDAP and Kerberos call lives here.

The connector reads one share of one file server with a domain service
account. The session never uses SMB 1, needs SMB 2.1 or later, and requires
signing. Encryption is required unless the connector config turns it off.

``smbclient`` keeps sessions in a connection cache. Each gateway has its own,
so two credentials for one server never share a session.

Permission sync also asks the domain's Active Directory about users and
groups, over LDAP with TLS and the same service account.
"""

import functools
import importlib
import os
import socket
import ssl
import sys
import threading
import weakref
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from types import ModuleType
from typing import Any, ClassVar, TypeVar, cast

import smbclient
from ldap3 import (
    BASE,
    KERBEROS,
    NONE,
    SAFE_SYNC,
    SASL,
    SIMPLE,
    SUBTREE,
    Server,
    Tls,
)
from ldap3 import Connection as LdapConnection
from ldap3.core.exceptions import (
    LDAPBindError,
    LDAPCertificateError,
    LDAPException,
    LDAPInsufficientAccessRightsResult,
    LDAPInvalidCredentialsResult,
    LDAPSocketOpenError,
    LDAPSocketReceiveError,
    LDAPSocketSendError,
    LDAPStartTLSError,
)
from ldap3.utils.conv import escape_filter_chars
from pydantic import ValidationError
from smbclient._io import SMBFileTransaction, SMBRawIO
from smbprotocol.connection import Connection
from smbprotocol.exceptions import (
    SMBAuthenticationError,
    SMBConnectionClosed,
    SMBException,
    SMBOSError,
    SMBResponseException,
)
from smbprotocol.file_info import InfoType
from smbprotocol.header import Commands, NtStatus, Smb2Flags
from smbprotocol.open import (
    CreateOptions,
    FilePipePrinterAccessMask,
    SMB2QueryInfoRequest,
    SMB2QueryInfoResponse,
)
from smbprotocol.session import Session
from spnego.exceptions import SpnegoError

from onyx.configs.constants import DocumentSource
from onyx.connectors.capabilities import CredentialCapability
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialInvalidError,
    InsufficientPermissionsError,
    SourceApiError,
    UnreachableValidationError,
)
from onyx.connectors.smb import srvsvc
from onyx.connectors.smb.config import (
    DEFAULT_SMB_PORT,
    SmbConnectorConfig,
    SmbCredentialBinding,
)
from onyx.connectors.smb.kerberos_config import register_realm
from onyx.connectors.smb.models import (
    FILE_ATTRIBUTE_REPARSE_POINT,
    DirectoryGroup,
    DirectoryGroupPage,
    DirectoryInfo,
    DirectorySidPage,
    DirectoryUser,
    DirectoryUserPage,
    EmailAttribute,
    KerberosTicket,
    LdapTlsMode,
    SmbAuthMethod,
    SmbCredentials,
    SmbEntry,
    SmbFile,
    SmbSessionInfo,
)
from onyx.connectors.smb.security_descriptor import (
    MalformedSecurityDescriptorError,
    SecurityDescriptor,
    parse_security_descriptor,
)
from onyx.connectors.smb.sid import MalformedSidError, sid_from_bytes
from onyx.connectors.source_operations import (
    OperationConsumes,
    SourceOperations,
    source_operation,
)
from onyx.server.security.models import connector_ssrf_enforced
from onyx.server.security.store import get_security_settings
from onyx.utils.logger import setup_logger
from onyx.utils.url import SSRFException, validate_outbound_http_url
from shared_configs.configs import MULTI_TENANT

logger = setup_logger()

CONFIG_HOST = "host"
CONFIG_SHARE = "share"
CONFIG_PORT = "port"
CONFIG_REQUIRE_ENCRYPTION = "require_encryption"

_CONNECTION_TIMEOUT_SECONDS = 20
# A peer that stops answering closes the connection after about two minutes.
# smbprotocol waits for a response with no time limit of its own.
_KEEPALIVE_IDLE_SECONDS = 60
_KEEPALIVE_INTERVAL_SECONDS = 15
_KEEPALIVE_PROBES = 4
# The walk holds one folder's listing in memory to sort it, about 1 KB per
# entry.
MAX_FOLDER_ENTRIES = 250_000
# Let other clients read, write and delete a file while Onyx reads it.
_SHARE_ALL = "rwd"
_SMB_2_1 = 0x210
# The message id of a notification the server sends unasked, e.g. an oplock break.
_UNSOLICITED_MESSAGE_ID = 0xFFFFFFFFFFFFFFFF
_DIALECT_NAMES: dict[int, str] = {
    0x202: "2.0.2",
    _SMB_2_1: "2.1",
    0x300: "3.0",
    0x302: "3.0.2",
    0x311: "3.1.1",
}

# NTSTATUS values:
# https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-erref/596a1078-e883-4972-9bbc-49e60bebca55
STATUS_ACCESS_DENIED = 0xC0000022
_ACCESS_DENIED_STATUSES = frozenset(
    {
        STATUS_ACCESS_DENIED,
        0xC0000061,  # STATUS_PRIVILEGE_NOT_HELD
        0xC00000CA,  # STATUS_NETWORK_ACCESS_DENIED
    }
)
_NOT_FOUND_STATUSES = frozenset(
    {
        0xC000000F,  # STATUS_NO_SUCH_FILE
        0xC0000033,  # STATUS_OBJECT_NAME_INVALID
        0xC0000034,  # STATUS_OBJECT_NAME_NOT_FOUND
        0xC000003A,  # STATUS_OBJECT_PATH_NOT_FOUND
        0xC0000056,  # STATUS_DELETE_PENDING
        0xC00000BA,  # STATUS_FILE_IS_A_DIRECTORY
        0xC0000103,  # STATUS_NOT_A_DIRECTORY
        0xC0000225,  # STATUS_NOT_FOUND
    }
)
_LOGON_STATUSES = frozenset(
    {
        0xC000006A,  # STATUS_WRONG_PASSWORD
        0xC000006D,  # STATUS_LOGON_FAILURE
        0xC000006E,  # STATUS_ACCOUNT_RESTRICTION
        0xC000006F,  # STATUS_INVALID_LOGON_HOURS
        0xC0000070,  # STATUS_INVALID_WORKSTATION
        0xC0000071,  # STATUS_PASSWORD_EXPIRED
        0xC0000072,  # STATUS_ACCOUNT_DISABLED
        0xC0000224,  # STATUS_PASSWORD_MUST_CHANGE
        0xC0000234,  # STATUS_ACCOUNT_LOCKED_OUT
    }
)
_NO_SHARE_STATUSES = frozenset(
    {
        0xC00000C9,  # STATUS_NETWORK_NAME_DELETED
        0xC00000CC,  # STATUS_BAD_NETWORK_NAME
    }
)

# The DACL alone: Onyx does not read the owner, the group or the audit list.
_DACL_SECURITY_INFORMATION = 0x4
# An access list holds at most 64 KiB. Samba refuses a larger output buffer,
# so a descriptor with a full-size access list does not fit.
_SECURITY_DESCRIPTOR_MAX_BYTES = 65_536
# In a compound request, the handle the request before it opened.
_RELATED_FILE_ID = b"\xff" * 16
# A share's descriptor fits in one RPC fragment. More is a server that loops.
_MAX_RPC_FRAGMENTS = 32

_LDAP_RECEIVE_TIMEOUT_SECONDS = 120
LDAP_PAGE_SIZE = 1000
# A listing still paging past this is a cursor that does not advance.
MAX_LDAP_PAGES = 10_000
_LDAP_SUCCESS = 0
_PAGED_RESULTS_CONTROL = "1.2.840.113556.1.4.319"
_MATCHING_RULE_BIT_AND = "1.2.840.113556.1.4.803"
# The groupType bit of a security group. A distribution group grants nothing.
_SECURITY_GROUP_TYPE = 0x80000000
# The userAccountControl bit of a disabled account.
_ACCOUNT_DISABLED = 0x2
_USER_FILTER = "(&(objectCategory=person)(objectClass=user))"
_ENABLED_FILTER = (
    f"(!(userAccountControl:{_MATCHING_RULE_BIT_AND}:={_ACCOUNT_DISABLED}))"
)
# Users with the attribute an email address is read from. MAIL falls back to
# the user principal name, as ``directory.user_email`` does.
_ADDRESS_FILTERS: dict[EmailAttribute, str] = {
    # An address holds "@", so a value of only spaces does not match.
    EmailAttribute.MAIL: "(|(mail=*@*)(userPrincipalName=*@*))",
    EmailAttribute.USER_PRINCIPAL_NAME: "(userPrincipalName=*@*)",
}
_GROUP_CATEGORY_FILTER = "(objectCategory=group)"
_SECURITY_GROUP_FILTER = (
    f"(&{_GROUP_CATEGORY_FILTER}"
    f"(groupType:{_MATCHING_RULE_BIT_AND}:={_SECURITY_GROUP_TYPE}))"
)
_USER_ATTRIBUTES = ["objectSid", "mail", "userPrincipalName", "userAccountControl"]
_GROUP_ATTRIBUTES = ["objectSid", "cn"]

T = TypeVar("T")


@functools.cache
def _kerberos_errors() -> tuple[type[Exception], ...]:
    """The error types of the Kerberos libraries. They are in the backend
    image and not in each development setup, since they compile against
    system headers. Without them only NTLM works. Loaded on first use, so an
    import of this module loads no native Kerberos library."""
    errors: list[type[Exception]] = [SpnegoError]
    try:
        errors.append(importlib.import_module("gssapi.exceptions").GSSError)
        errors.append(importlib.import_module("krb5").Krb5Error)
    except ImportError:
        logger.debug("The Kerberos libraries are not installed")
    return tuple(errors)


def _kerberos_library(name: str) -> ModuleType:
    try:
        return importlib.import_module(name)
    except ImportError as e:
        raise ConnectorValidationError(
            "This Onyx deployment has no Kerberos libraries (gssapi and krb5), "
            "so only NTLM works. The Onyx backend image holds them."
        ) from e


class SmbRequestError(SourceApiError):
    """The file server answered with an error the gateway does not map."""


class SmbNotFoundError(ConnectorValidationError):
    """The file or folder does not exist, e.g. it was deleted or renamed after
    the listing."""


class SmbAccessDeniedError(InsufficientPermissionsError):
    """The service account may not open the file or folder."""


def validate_network_host(host: str, role: str) -> None:
    """Applies the shared connector network policy to a host an admin names.
    A file server is on a private network in the normal case, which a
    multi-tenant deployment must never reach. Elsewhere the SSRF protection
    level decides: private hosts are reachable only when an admin relaxed it,
    and cloud metadata stays blocked either way."""
    if MULTI_TENANT:
        raise ConnectorValidationError(
            "Windows file shares are available on self-hosted Onyx only."
        )
    enforced: bool = connector_ssrf_enforced(
        get_security_settings().ssrf_protection_level
    )
    try:
        validate_outbound_http_url(
            # An IPv6 address needs brackets in a URL.
            f"https://[{host}]" if ":" in host else f"https://{host}",
            allow_private_network=not enforced,
            block_link_local_only=not enforced,
        )
    except (SSRFException, ValueError) as e:
        hint: str = (
            " To reach a host on a private network, an operator must lower the "
            "SSRF protection level in the security settings."
            if enforced
            else ""
        )
        raise ConnectorValidationError(
            f"Onyx may not connect to the {role} '{host}': {e}.{hint}"
        ) from e


def _close_connections(connection_cache: dict[str, Connection]) -> None:
    try:
        smbclient.reset_connection_cache(
            fail_on_error=False, connection_cache=connection_cache
        )
    except Exception:
        logger.debug("Closing SMB connections failed", exc_info=True)


def _socket(connection: Connection) -> socket.socket | None:
    # smbprotocol has no public handle to its socket.
    transport = connection.transport
    return transport._sock if transport is not None else None  # noqa: SLF001


def _require_protected_responses(connection: Connection) -> None:
    """Makes the connection refuse a response that is neither signed nor
    encrypted as its session requires. smbprotocol accepts a response with no
    signature, and a plaintext response on an encrypted session, so a host on
    the path could change what Onyx reads. The check raises in the
    connection's reader thread, which closes the connection."""
    verify: Callable[..., None] = connection.verify_signature

    def verify_protected(header: Any, session_id: int, force: bool = False) -> None:
        session: Session | None = connection.session_table.get(session_id)
        if (
            session is not None
            and not force
            and header["command"].get_value() != Commands.SMB2_SESSION_SETUP
            and header["status"].get_value() != NtStatus.STATUS_PENDING
            and header["message_id"].get_value() != _UNSOLICITED_MESSAGE_ID
        ):
            # Only a response that was not encrypted reaches this check.
            if session.encrypt_data:
                raise SMBException(
                    "The file server sent a response without encryption on an "
                    "encrypted session."
                )
            if session.signing_required and not header["flags"].has_flag(
                Smb2Flags.SMB2_FLAGS_SIGNED
            ):
                raise SMBException(
                    "The file server sent a response without a signature."
                )
        verify(header, session_id, force)

    # smbprotocol has no hook for this.
    connection.verify_signature = verify_protected  # ty: ignore[invalid-assignment]


def _peer_address(connection: Connection) -> str | None:
    """The address the connection's socket reached."""
    sock: socket.socket | None = _socket(connection)
    if sock is None:
        return None
    try:
        return str(sock.getpeername()[0])
    except OSError:
        return None


class _PolicedConnectionCache(dict[str, Connection]):
    """The connection cache smbclient uses for one gateway, with the network
    policy on every server it holds.

    smbclient follows a DFS referral to the server the referral names, and
    signs in there with the same account. It looks a server up here before it
    connects, and stores the connection here after it negotiates and before
    it signs in. So no account proof goes to a server that fails the policy:
    not to a referral target, and not to an address that a name resolved to
    only after the check (DNS rebinding). Each server must also offer SMB 2.1
    or later, and each connection gets TCP keepalive before the sign-in.
    """

    def __init__(self) -> None:
        super().__init__()
        self._allowed_hosts: set[str] = set()

    def get(self, key: object, default: Any = None, /) -> Any:
        """``key`` is ``<server>:<port>``."""
        host: str = str(key).rsplit(":", 1)[0]
        if host not in self._allowed_hosts:
            validate_network_host(host, "file server")
            self._allowed_hosts.add(host)
        return super().get(key, default)

    def __setitem__(self, key: str, connection: Connection) -> None:
        peer: str | None = _peer_address(connection)
        try:
            if peer is None:
                raise ConnectorValidationError(
                    f"Onyx cannot tell which address '{key}' connected to."
                )
            validate_network_host(peer, "file server address")
            dialect: int = _dialect(connection)
            if dialect < _SMB_2_1:
                raise ConnectorValidationError(
                    f"The file server '{key}' offers only SMB "
                    f"{_dialect_name(dialect)}. Onyx needs SMB 2.1 or later."
                )
        except ConnectorValidationError:
            connection.disconnect(close=False)
            raise
        _enable_keepalive(connection)
        _require_protected_responses(connection)
        super().__setitem__(key, connection)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _from_timestamp(seconds: float) -> datetime:
    return datetime.fromtimestamp(seconds, tz=timezone.utc)


def _dialect(connection: Connection) -> int:
    dialect: int | None = connection.dialect
    if dialect is None:
        raise RuntimeError("Bug: a connected session has a negotiated dialect.")
    return dialect


def _dialect_name(dialect: int) -> str:
    return _DIALECT_NAMES.get(dialect, hex(dialect))


def _status(error: Exception) -> int | None:
    if isinstance(error, SMBOSError):
        return error.ntstatus
    if isinstance(error, SMBResponseException):
        return error.status
    return None


class DirectoryRequestError(SourceApiError):
    """The domain controller answered with an error the gateway does not map."""


def _text(entry: dict[str, Any], attribute: str) -> str | None:
    """The first value of a text attribute. None when the entry has none."""
    values: list[bytes] = entry["raw_attributes"].get(attribute) or []
    return values[0].decode("utf-8", errors="replace") if values else None


def _sid(entry: dict[str, Any]) -> str | None:
    values: list[bytes] = entry["raw_attributes"].get("objectSid") or []
    if not values:
        return None
    try:
        return sid_from_bytes(values[0])
    except MalformedSidError:
        return None


def _directory_user(entry: dict[str, Any]) -> DirectoryUser | None:
    sid: str | None = _sid(entry)
    if sid is None:
        return None
    account_control: str | None = _text(entry, "userAccountControl")
    return DirectoryUser(
        sid=sid,
        mail=_text(entry, "mail"),
        user_principal_name=_text(entry, "userPrincipalName"),
        enabled=not (int(account_control or 0) & _ACCOUNT_DISABLED),
    )


def _directory_group(entry: dict[str, Any]) -> DirectoryGroup | None:
    sid: str | None = _sid(entry)
    if sid is None:
        return None
    return DirectoryGroup(
        sid=sid, distinguished_name=str(entry["dn"]), name=_text(entry, "cn")
    )


class SmbSourceOperations(SourceOperations):
    source = DocumentSource.SMB
    sdk_modules = ("smbclient", "smbprotocol", "spnego", "ldap3", "gssapi", "krb5")
    config_keys = frozenset(
        {CONFIG_HOST, CONFIG_SHARE, CONFIG_PORT, CONFIG_REQUIRE_ENCRYPTION}
    )

    # Guards the creation of each gateway's own lock. Gateways do not define
    # __init__, so the lock is made on first use.
    _lock_guard: ClassVar[threading.Lock] = threading.Lock()
    _connection_cache: dict[str, Connection] | None = None
    _validated_host: str | None = None
    # The values _prepare_kerberos last registered.
    _kerberos_key: tuple[str, ...] | None = None
    _ldap_connection: LdapConnection | None = None

    @property
    def _session_lock(self) -> threading.RLock:
        """Guards this gateway's lazy session build: the check runner calls one
        gateway from several threads. One per gateway, so a server that does
        not answer blocks only its own gateway. An smbprotocol connection is
        thread safe."""
        lock: threading.RLock | None = self.__dict__.get("_instance_lock")
        if lock is None:
            with self._lock_guard:
                lock = self.__dict__.setdefault("_instance_lock", threading.RLock())
        return lock

    def _config(self) -> SmbConnectorConfig:
        try:
            return SmbConnectorConfig.model_validate(
                self.connector_specific_config or {}
            )
        except ValidationError as e:
            raise ConnectorValidationError("Set a valid file server and share.") from e

    def _host(self) -> str:
        """The file server alone, which the reachability and sign-in checks
        need before a share is chosen."""
        try:
            return SmbCredentialBinding.model_validate(
                self.connector_specific_config or {}
            ).host
        except ValidationError as e:
            raise ConnectorValidationError("Set a valid file server.") from e

    def _port(self) -> int:
        value: Any = (self.connector_specific_config or {}).get(CONFIG_PORT)
        return int(value) if value else DEFAULT_SMB_PORT

    def _require_encryption(self) -> bool:
        value: Any = (self.connector_specific_config or {}).get(
            CONFIG_REQUIRE_ENCRYPTION
        )
        return True if value is None else bool(value)

    def _credentials(self) -> SmbCredentials:
        try:
            return SmbCredentials.model_validate(
                self.credentials_provider.get_credentials()
            )
        except ValidationError as e:
            raise CredentialInvalidError(
                "The credential is not a Windows file share credential."
            ) from e

    def _uses_kerberos(self) -> bool:
        return self._credentials().authentication_method is SmbAuthMethod.KERBEROS

    def _checked_host(self) -> str:
        host: str = self._host()
        if self._validated_host != host:
            validate_network_host(host, "file server")
            self._validated_host = host
        return host

    def _cache(self) -> dict[str, Connection]:
        if self._connection_cache is None:
            with self._session_lock:
                if self._connection_cache is None:
                    cache: dict[str, Connection] = _PolicedConnectionCache()
                    # Each connection owns a socket and a reader thread.
                    weakref.finalize(self, _close_connections, cache)
                    self._connection_cache = cache
        return self._connection_cache

    def _session_kwargs(self) -> dict[str, Any]:
        """The connection arguments every smbclient call takes."""
        credentials: SmbCredentials = self._credentials()
        kerberos: bool = credentials.authentication_method is SmbAuthMethod.KERBEROS
        if kerberos:
            self._prepare_kerberos(credentials)
        return {
            "username": (
                credentials.kerberos_principal if kerberos else credentials.account_name
            ),
            "password": credentials.smb_password,
            "port": self._port(),
            # None lets the server decide.
            "encrypt": True if self._require_encryption() else None,
            "connection_timeout": _CONNECTION_TIMEOUT_SECONDS,
            "connection_cache": self._cache(),
            "auth_protocol": credentials.authentication_method.value,
            "require_signing": True,
        }

    def _prepare_kerberos(self, credentials: SmbCredentials) -> None:
        """Makes the realm known to the Kerberos library. Onyx gets a ticket
        with the account's password, so the password proof goes to the KDC,
        which follows the network policy like each other server. Done once
        for each set of values: each SMB request calls it."""
        # A directory check runs with no connector, so with no file server.
        # A credential-only check can carry a config with no file server.
        service_hosts: list[str] = (
            [self._host(), credentials.ldap_host]
            if (self.connector_specific_config or {}).get(CONFIG_HOST)
            else [credentials.ldap_host]
        )
        key: tuple[str, ...] = (
            credentials.kerberos_principal,
            credentials.kerberos_realm,
            credentials.kerberos_kdc,
            *service_hosts,
        )
        if self._kerberos_key == key:
            return
        with self._session_lock:
            if self._kerberos_key == key:
                return
            _kerberos_library("gssapi")
            principal_realm: str = credentials.kerberos_principal.rsplit("@", 1)[-1]
            if principal_realm != credentials.kerberos_realm:
                raise CredentialInvalidError(
                    f"The username names the realm {principal_realm}, and the "
                    f"credential names the realm {credentials.kerberos_realm}."
                )
            kdc_addresses: list[str] = []
            if credentials.kerberos_kdc:
                validate_network_host(credentials.kerberos_kdc, "Kerberos KDC")
                kdc_addresses = _resolve_addresses(credentials.kerberos_kdc)
                # The Kerberos library connects to these addresses, not to
                # the name, so a name that resolves differently later changes
                # nothing.
                for address in kdc_addresses:
                    validate_network_host(address, "Kerberos KDC address")
            try:
                register_realm(
                    credentials.kerberos_realm,
                    credentials.kerberos_kdc or None,
                    kdc_addresses,
                    service_hosts,
                )
            except ValueError as e:
                raise CredentialInvalidError(
                    f"The Kerberos settings are not valid: {e}"
                ) from e
            self._kerberos_key = key

    def _session(self) -> Session:
        """The signed-in session, made once. smbclient reuses it for every
        call with the same arguments."""
        host: str = self._checked_host()
        with self._session_lock:
            try:
                session: Session = smbclient.register_session(
                    host, **self._session_kwargs()
                )
            except Exception:
                # smbclient keeps a session whose setup failed, e.g. one that
                # could not turn on encryption. Reusing it would skip the check.
                _close_connections(self._cache())
                raise
            if self._require_encryption() and not session.encrypt_data:
                _close_connections(self._cache())
                raise ConnectorValidationError(
                    f"The file server '{host}' did not encrypt the session."
                )
            return session

    def _unc(self, path: str) -> str:
        """The UNC path of a path inside the share. Empty for the share root."""
        config: SmbConnectorConfig = self._config()
        root: str = f"\\\\{config.host}\\{config.share}"
        return f"{root}\\{path.replace('/', '\\')}" if path else root

    def _map_error(self, error: Exception, target: str) -> Exception:
        host: str = self._host()
        status: int | None = _status(error)
        if self._uses_kerberos():
            kerberos_error: Exception | None = _kerberos_error(error, host)
            if kerberos_error is not None:
                return kerberos_error
        elif isinstance(error, SpnegoError):
            return CredentialInvalidError(
                f"The NTLM sign-in of the service account to the file server "
                f"'{host}' failed: {error}"
            )
        if isinstance(error, SMBAuthenticationError) or status in _LOGON_STATUSES:
            return CredentialInvalidError(
                f"The file server '{host}' rejected the service account: {error}"
            )
        if status in _ACCESS_DENIED_STATUSES:
            return SmbAccessDeniedError(
                f"The service account may not read {target}. Give it read access."
            )
        if status in _NO_SHARE_STATUSES:
            return ConnectorValidationError(
                f"The share '{self._config().share}' does not exist on '{host}'."
            )
        if status in _NOT_FOUND_STATUSES:
            return SmbNotFoundError(f"{target} does not exist.")
        if status is not None:
            return SmbRequestError(
                f"The file server '{host}' failed on {target}: {error}",
                status_code=None,
            )
        if isinstance(error, SMBConnectionClosed | OSError | ValueError):
            return UnreachableValidationError(
                f"Onyx cannot reach the file server '{host}' on port "
                f"{self._port()}: {error}"
            )
        if isinstance(error, SMBException) and "encrypt" in str(error).lower():
            return ConnectorValidationError(
                f"The file server '{host}' does not support SMB 3 encryption. "
                "Turn off 'Require encryption' only if the server cannot be "
                "upgraded."
            )
        return SmbRequestError(
            f"The file server '{host}' failed on {target}: {error}", status_code=None
        )

    def _call(self, action: Callable[[], T], target: str) -> T:
        """Runs one SMB request and maps its failure. ``target`` names what
        was requested, for the message. A connection that the server closed
        is made again once."""
        for attempt in range(2):
            try:
                self._session()
                return action()
            except SMBConnectionClosed as e:
                _close_connections(self._cache())
                if attempt:
                    raise self._map_error(e, target) from e
            except (ConnectorValidationError, SourceApiError):
                raise
            # smbprotocol raises ValueError for a failed TCP connection.
            except (SMBException, OSError, ValueError, *_kerberos_errors()) as e:
                if not isinstance(e, SMBOSError | SMBResponseException):
                    # Not a file's error: a failed session, e.g. at a DFS
                    # referral target, must not stay in the cache.
                    _close_connections(self._cache())
                raise self._map_error(e, target) from e
        raise RuntimeError("Bug: the retry loop always returns or raises.")

    @source_operation(
        capabilities=(CredentialCapability.INDEXING,),
        consumes=OperationConsumes.CONFIG,
    )
    def check_reachable(self) -> None:
        """Opens and closes a TCP connection to the SMB port."""
        host: str = self._checked_host()
        port: int = self._port()
        try:
            with socket.create_connection(
                (host, port), timeout=_CONNECTION_TIMEOUT_SECONDS
            ) as sock:
                # The name can resolve to another address than the one the
                # policy saw.
                validate_network_host(str(sock.getpeername()[0]), "file server address")
        except OSError as e:
            raise UnreachableValidationError(
                f"Onyx cannot reach the file server '{host}' on port {port}: {e}"
            ) from e

    @source_operation(
        capabilities=(CredentialCapability.INDEXING,),
        consumes=OperationConsumes.BOTH,
    )
    def connect(self) -> SmbSessionInfo:
        """Signs in to the file server and reports what was negotiated."""

        def info() -> SmbSessionInfo:
            session: Session = self._session()
            connection: Connection = session.connection
            encrypted: bool = bool(session.encrypt_data)
            return SmbSessionInfo(
                dialect=_dialect_name(_dialect(connection)),
                # An encrypted message is not signed again: encryption
                # authenticates it.
                signing_required=bool(session.signing_required) or encrypted,
                encrypted=encrypted,
            )

        return self._call(info, "the sign-in")

    @source_operation(
        capabilities=(CredentialCapability.INDEXING,),
        consumes=OperationConsumes.BOTH,
    )
    def list_folder(self, *, path: str) -> list[SmbEntry]:
        """Every entry of one folder, in the server's order. The listing
        carries each entry's attributes and timestamps, so a walk needs no
        request per file."""
        unc: str = self._unc(path)

        def read() -> list[SmbEntry]:
            entries: list[SmbEntry] = []
            for entry in smbclient.scandir(unc, **self._session_kwargs()):
                if len(entries) >= MAX_FOLDER_ENTRIES:
                    raise ConnectorValidationError(
                        f"The folder '{unc}' holds more than {MAX_FOLDER_ENTRIES} "
                        "entries. Add it to the excluded folders."
                    )
                entries.append(
                    SmbEntry(
                        name=entry.name,
                        attributes=entry.smb_info.file_attributes,
                        creation_time=_aware(entry.smb_info.creation_time),
                        last_write_time=_aware(entry.smb_info.last_write_time),
                        change_time=_aware(entry.smb_info.change_time),
                        size=entry.smb_info.end_of_file,
                    )
                )
            return entries

        try:
            return self._call(read, f"the folder '{unc}'")
        except SmbNotFoundError as e:
            if path:
                raise
            # smbclient looks for a DFS referral before it gives up on a
            # share, and then reports the share as a missing path.
            raise ConnectorValidationError(
                f"The share '{self._config().share}' does not exist on "
                f"'{self._host()}'."
            ) from e

    @source_operation(
        capabilities=(CredentialCapability.INDEXING,),
        consumes=OperationConsumes.BOTH,
    )
    def stat(self, *, path: str) -> SmbEntry:
        """One file or folder. A reparse point is not followed."""
        unc: str = self._unc(path)

        def read() -> SmbEntry:
            result = smbclient.stat(
                unc, follow_symlinks=False, **self._session_kwargs()
            )
            return SmbEntry(
                name=path.rsplit("/", 1)[-1],
                attributes=result.st_file_attributes,
                # smbclient names the creation time st_ctime.
                creation_time=_from_timestamp(result.st_ctime),
                last_write_time=_from_timestamp(result.st_mtime),
                change_time=_from_timestamp(result.st_chgtime),
                size=result.st_size,
            )

        return self._call(read, f"'{unc}'")

    @source_operation(
        capabilities=(CredentialCapability.INDEXING,),
        consumes=OperationConsumes.BOTH,
    )
    def read_file(self, *, path: str, max_bytes: int) -> SmbFile:
        """The file's content, or None for it when the file is larger than
        ``max_bytes``."""
        unc: str = self._unc(path)

        def download() -> SmbFile:
            with smbclient.open_file(
                unc,
                mode="rb",
                share_access=_SHARE_ALL,
                # The walk listed a file. A link put in its place since then
                # is opened itself, not followed, and then refused.
                create_options=CreateOptions.FILE_OPEN_REPARSE_POINT,
                **self._session_kwargs(),
            ) as file:
                raw: SMBRawIO = cast(SMBRawIO, file.raw)
                # Set by the open's response.
                attributes: int = raw.fd.file_attributes or 0
                if attributes & FILE_ATTRIBUTE_REPARSE_POINT:
                    raise SmbNotFoundError(
                        f"'{unc}' is now a link, which the walk does not follow."
                    )
                size: int = file.seek(0, os.SEEK_END)
                if size > max_bytes:
                    return SmbFile(size=size, content=None)
                file.seek(0)
                # One byte more shows a file that grew after the size was read.
                content: bytes = file.read(max_bytes + 1)
                if len(content) > max_bytes:
                    return SmbFile(size=len(content), content=None)
                return SmbFile(size=len(content), content=content)

        return self._call(download, f"the file '{unc}'")

    @source_operation(
        capabilities=(CredentialCapability.INDEXING,),
        consumes=OperationConsumes.BOTH,
        untested=(
            "The same open as read_file, which smb_file_read exercises, "
            "closed before any read."
        ),
    )
    def check_readable(self, *, path: str) -> None:
        """Opens the file for reading and closes it, reading nothing.
        Raises SmbAccessDeniedError when the account may not read it."""
        unc: str = self._unc(path)

        def open_and_close() -> None:
            with smbclient.open_file(
                unc,
                mode="rb",
                share_access=_SHARE_ALL,
                create_options=CreateOptions.FILE_OPEN_REPARSE_POINT,
                **self._session_kwargs(),
            ):
                pass

        self._call(open_and_close, f"the file '{unc}'")

    @source_operation(
        capabilities=(CredentialCapability.INDEXING,),
        consumes=OperationConsumes.BOTH,
    )
    def get_kerberos_ticket(self) -> KerberosTicket | None:
        """Asks the KDC for a ticket-granting ticket with the service
        account's password. The ticket is not kept. None for a credential
        that does not use Kerberos."""
        credentials: SmbCredentials = self._credentials()
        if credentials.authentication_method is not SmbAuthMethod.KERBEROS:
            return None
        self._prepare_kerberos(credentials)
        krb5: ModuleType = _kerberos_library("krb5")
        try:
            context = krb5.init_context()
            principal = krb5.parse_name_flags(
                context, credentials.kerberos_principal.encode()
            )
            krb5.get_init_creds_password(
                context,
                principal,
                krb5.get_init_creds_opt_alloc(context),
                password=credentials.smb_password.encode(),
            )
        except _kerberos_errors() as e:
            raise (
                _kerberos_error(e, self._host())
                or CredentialInvalidError(f"The KDC issued no ticket: {e}")
            ) from e
        return KerberosTicket(principal=credentials.kerberos_principal)

    @source_operation(
        capabilities=(CredentialCapability.DOC_PERMISSION_SYNC,),
        consumes=OperationConsumes.BOTH,
    )
    def read_security_descriptor(self, *, path: str) -> SecurityDescriptor:
        """The access list (DACL) of a file or folder. An empty ``path`` is
        the share root. One round trip: open with READ_CONTROL, query, close.

        smbclient has no public call for this, so it uses smbclient's file
        transaction, which also follows a DFS referral. The smbprotocol
        version is pinned for it."""
        unc: str = self._unc(path)

        def read() -> bytes:
            raw = SMBRawIO(
                unc,
                mode="r",
                share_access=_SHARE_ALL,
                desired_access=FilePipePrinterAccessMask.READ_CONTROL,
                file_attributes=0,
                # Reads a link's own access list. The walk never follows one.
                create_options=CreateOptions.FILE_OPEN_REPARSE_POINT,
                **self._session_kwargs(),
            )
            query = SMB2QueryInfoRequest()
            query["info_type"] = InfoType.SMB2_0_INFO_SECURITY
            query["output_buffer_length"] = _SECURITY_DESCRIPTOR_MAX_BYTES
            query["additional_information"] = _DACL_SECURITY_INFORMATION
            query["file_id"] = _RELATED_FILE_ID

            def receive(request: Any) -> bytes:
                response = raw.fd.connection.receive(request)
                query_response = SMB2QueryInfoResponse()
                query_response.unpack(response["data"].get_value())
                return bytes(query_response["buffer"].get_value())

            transaction = SMBFileTransaction(raw)
            transaction += (query, receive)
            transaction.commit()
            if not transaction.results:
                raise SmbRequestError(
                    f"The file server returned no access list for '{unc}'.",
                    status_code=None,
                )
            return bytes(transaction.results[0])

        target: str = f"the access list of '{unc}'"
        data: bytes = self._call(read, target)
        # Parsed outside the request: a malformed answer is the server's
        # error, not a lost connection.
        try:
            return parse_security_descriptor(data)
        except MalformedSecurityDescriptorError as e:
            raise SmbRequestError(
                f"The file server '{self._host()}' returned a malformed {target}: {e}",
                status_code=None,
            ) from e

    @source_operation(
        capabilities=(CredentialCapability.DOC_PERMISSION_SYNC,),
        consumes=OperationConsumes.BOTH,
    )
    def read_share_security_descriptor(self) -> SecurityDescriptor | None:
        """The share's own permissions (the share ACL, not NTFS), through the
        Server Service RPC. None when the server does not show them: Windows
        shows them only to an administrator of the file server, and some
        servers do not offer the call."""
        config: SmbConnectorConfig = self._config()
        pipe: str = f"\\\\{config.host}\\IPC$\\{srvsvc.PIPE_NAME}"
        target: str = f"the permissions of the share '{config.share}'"

        def call() -> bytes | None:
            with smbclient.open_file(
                pipe,
                mode="r+b",
                buffering=0,
                file_type="pipe",
                **self._session_kwargs(),
            ) as rpc:
                rpc.write(srvsvc.bind_request())
                srvsvc.check_bind_ack(rpc.read(srvsvc.MAX_FRAGMENT_BYTES))
                rpc.write(srvsvc.share_info_request(config.share))
                fragments: list[bytes] = []
                for _ in range(_MAX_RPC_FRAGMENTS):
                    fragment: bytes = rpc.read(srvsvc.MAX_FRAGMENT_BYTES)
                    fragments.append(fragment)
                    if srvsvc.is_last_fragment(fragment):
                        return srvsvc.parse_share_info(srvsvc.response_stub(fragments))
                raise srvsvc.SrvsvcError(
                    f"The response passed {_MAX_RPC_FRAGMENTS} fragments."
                )

        try:
            data: bytes | None = self._call(call, target)
        except (SmbAccessDeniedError, srvsvc.SrvsvcAccessDeniedError):
            return None
        except (srvsvc.SrvsvcUnsupportedError, SmbNotFoundError):
            # SmbNotFoundError here is the srvsvc pipe: a missing share is
            # the call's own status, SrvsvcShareNotFoundError.
            logger.info("The file server does not offer the share permissions RPC")
            return None
        except srvsvc.SrvsvcShareNotFoundError as e:
            raise ConnectorValidationError(
                f"The share '{config.share}' does not exist on '{config.host}'."
            ) from e
        except srvsvc.SrvsvcError as e:
            raise SmbRequestError(
                f"The file server '{config.host}' failed on {target}: {e}",
                status_code=None,
            ) from e
        if data is None:
            logger.info("The file server returned no share permissions")
            return None
        return parse_security_descriptor(data)

    def _directory_host(self, credentials: SmbCredentials) -> str:
        if not credentials.ldap_host:
            raise ConnectorValidationError(
                "The credential names no LDAP host. Permission sync asks a "
                "domain controller about users and groups."
            )
        return credentials.ldap_host

    def _open_ldap(self) -> LdapConnection:
        """A bound connection. The password goes out only after TLS is up
        and the address the socket reached passed the network policy."""
        credentials: SmbCredentials = self._credentials()
        host: str = self._directory_host(credentials)
        validate_network_host(host, "domain controller")
        server = Server(
            host,
            port=credentials.directory_port,
            use_ssl=credentials.ldap_tls is LdapTlsMode.LDAPS,
            tls=Tls(
                validate=ssl.CERT_REQUIRED,
                ca_certs_data=credentials.ldap_ca_cert or None,
            ),
            get_info=NONE,
            connect_timeout=_CONNECTION_TIMEOUT_SECONDS,
        )
        kerberos: bool = credentials.authentication_method is SmbAuthMethod.KERBEROS
        connection = LdapConnection(
            server,
            client_strategy=SAFE_SYNC,
            auto_bind=False,
            # A referral names another server. Following it would send the
            # account's proof there.
            auto_referrals=False,
            read_only=True,
            raise_exceptions=True,
            receive_timeout=_LDAP_RECEIVE_TIMEOUT_SECONDS,
            **(
                {
                    "authentication": SASL,
                    "sasl_mechanism": KERBEROS,
                    # The server's name, no other identity, and the ticket.
                    "sasl_credentials": (
                        None,
                        None,
                        self._kerberos_credentials(credentials),
                    ),
                }
                if kerberos
                else {
                    "authentication": SIMPLE,
                    "user": credentials.account_name,
                    "password": credentials.smb_password,
                }
            ),
        )
        connection.open()
        try:
            ldap_socket: socket.socket | None = connection.socket
            if ldap_socket is None:
                raise UnreachableValidationError(
                    f"Onyx cannot reach the domain controller '{host}'."
                )
            validate_network_host(
                str(ldap_socket.getpeername()[0]), "domain controller address"
            )
            if credentials.ldap_tls is LdapTlsMode.STARTTLS:
                connection.start_tls()
            connection.bind()
        except Exception:
            _close_ldap(connection)
            raise
        return connection

    def _kerberos_credentials(self, credentials: SmbCredentials) -> Any:
        """A ticket-granting ticket for the service account, from its
        password. It lives in this process's memory only."""
        self._prepare_kerberos(credentials)
        gssapi: ModuleType = _kerberos_library("gssapi")
        return gssapi.raw.acquire_cred_with_password(
            gssapi.Name(
                credentials.kerberos_principal, gssapi.NameType.kerberos_principal
            ),
            credentials.smb_password.encode(),
            usage="initiate",
            mechs=[gssapi.MechType.kerberos],
        ).creds

    def _ldap(self) -> LdapConnection:
        # A local copy: another thread's _drop_ldap can clear the field.
        connection: LdapConnection | None = self._ldap_connection
        if connection is None:
            with self._session_lock:
                connection = self._ldap_connection
                if connection is None:
                    connection = self._open_ldap()
                    self._ldap_connection = connection
        return connection

    def _drop_ldap(self) -> None:
        with self._session_lock:
            connection: LdapConnection | None = self._ldap_connection
            self._ldap_connection = None
        if connection is not None:
            _close_ldap(connection)

    def _map_ldap_error(self, error: Exception, target: str) -> Exception:
        host: str = self._credentials().ldap_host
        if self._uses_kerberos():
            kerberos_error: Exception | None = _kerberos_error(error, host)
            if kerberos_error is not None:
                return kerberos_error
        if isinstance(error, LDAPInvalidCredentialsResult | LDAPBindError):
            return CredentialInvalidError(
                f"The domain controller '{host}' rejected the service account."
            )
        if isinstance(error, LDAPInsufficientAccessRightsResult):
            return InsufficientPermissionsError(
                f"The service account may not read {target} from the directory."
            )
        if isinstance(error, LDAPCertificateError | LDAPStartTLSError | ssl.SSLError):
            return ConnectorValidationError(
                f"Onyx does not trust the TLS certificate of '{host}': {error}. "
                "Add the certificate of the authority that signed it to the "
                "credential, and use the name the certificate holds."
            )
        if isinstance(error, LDAPSocketOpenError | OSError):
            # ldap3 wraps a failed certificate check in a socket error.
            if "certificate" in str(error).lower():
                return ConnectorValidationError(
                    f"Onyx does not trust the TLS certificate of '{host}': "
                    f"{error}. Add the certificate of the authority that "
                    "signed it to the credential, and use the name the "
                    "certificate holds."
                )
            return UnreachableValidationError(
                f"Onyx cannot reach the domain controller '{host}': {error}"
            )
        return DirectoryRequestError(
            f"The domain controller '{host}' failed on {target}: {error}",
            status_code=None,
        )

    def _ldap_search(
        self,
        *,
        base: str,
        search_filter: str,
        attributes: list[str],
        target: str,
        scope: str = SUBTREE,
        cookie: bytes | None = None,
        page_size: int | None = None,
    ) -> tuple[list[dict[str, Any]], bytes | None]:
        """One search, or one page of it. Returns the entries and the cookie
        of the next page. A connection the server closed is made again once."""
        for attempt in range(2):
            try:
                _, result, response, _ = self._ldap().search(
                    base,
                    search_filter,
                    search_scope=scope,
                    attributes=attributes,
                    paged_size=page_size,
                    paged_cookie=cookie,
                )
            except (LDAPSocketReceiveError, LDAPSocketSendError) as e:
                self._drop_ldap()
                if attempt:
                    raise self._map_ldap_error(e, target) from e
                continue
            except (ConnectorValidationError, SourceApiError):
                raise
            except (LDAPException, OSError, *_kerberos_errors()) as e:
                self._drop_ldap()
                raise self._map_ldap_error(e, target) from e
            code: int | None = result.get("result")
            if code != _LDAP_SUCCESS:
                # ldap3 does not raise for a size limit, a time limit or a
                # referral. Their entries are a part of the answer only.
                raise DirectoryRequestError(
                    f"The domain controller '{self._credentials().ldap_host}' "
                    f"gave an incomplete answer on {target}: "
                    f"{result.get('description')} ({code})",
                    status_code=None,
                )
            entries: list[dict[str, Any]] = [
                entry
                for entry in response or []
                if entry.get("type") == "searchResEntry"
            ]
            next_cookie: bytes | None = (
                ((result.get("controls") or {}).get(_PAGED_RESULTS_CONTROL) or {})
                .get("value", {})
                .get("cookie")
            )
            return entries, next_cookie or None
        raise RuntimeError("Bug: the retry loop always returns or raises.")

    @source_operation(
        capabilities=(
            CredentialCapability.DOC_PERMISSION_SYNC,
            CredentialCapability.EXTERNAL_GROUP_SYNC,
        ),
        consumes=OperationConsumes.CREDENTIAL,
    )
    def get_directory_info(self) -> DirectoryInfo:
        """Binds to the domain controller and reads the domain's name and SID."""
        target: str = "the domain"
        roots, _ = self._ldap_search(
            base="",
            search_filter="(objectClass=*)",
            attributes=["defaultNamingContext"],
            scope=BASE,
            target=target,
        )
        base_dn: str | None = _text(roots[0], "defaultNamingContext") if roots else None
        if not base_dn:
            raise DirectoryRequestError(
                "The LDAP server names no domain. Is it an Active Directory "
                "domain controller?",
                status_code=None,
            )
        domains, _ = self._ldap_search(
            base=base_dn,
            search_filter="(objectClass=*)",
            attributes=["objectSid"],
            scope=BASE,
            target=target,
        )
        domain_sid: str | None = _sid(domains[0]) if domains else None
        if domain_sid is None:
            raise InsufficientPermissionsError(
                f"The service account may not read the domain object '{base_dn}'."
            )
        return DirectoryInfo(base_dn=base_dn, domain_sid=domain_sid)

    @source_operation(
        capabilities=(
            CredentialCapability.DOC_PERMISSION_SYNC,
            CredentialCapability.EXTERNAL_GROUP_SYNC,
        ),
        consumes=OperationConsumes.CREDENTIAL,
    )
    def list_directory_users(
        self,
        *,
        base_dn: str,
        cookie: bytes | None = None,
        page_size: int = LDAP_PAGE_SIZE,
        enabled_only: bool = False,
        with_address: EmailAttribute | None = None,
    ) -> DirectoryUserPage:
        """One page of the domain's user accounts. Computers are left out.
        ``enabled_only`` leaves out disabled accounts. ``with_address`` keeps
        only the users with an address in that attribute."""
        terms: list[str] = [_USER_FILTER]
        if enabled_only:
            terms.append(_ENABLED_FILTER)
        if with_address is not None:
            terms.append(_ADDRESS_FILTERS[with_address])
        entries, next_cookie = self._ldap_search(
            base=base_dn,
            search_filter=f"(&{''.join(terms)})",
            attributes=_USER_ATTRIBUTES,
            cookie=cookie,
            page_size=page_size,
            target="the domain's users",
        )
        return DirectoryUserPage(
            users=[
                user
                for entry in entries
                if (user := _directory_user(entry)) is not None
            ],
            cookie=next_cookie,
        )

    @source_operation(
        capabilities=(CredentialCapability.EXTERNAL_GROUP_SYNC,),
        consumes=OperationConsumes.CREDENTIAL,
    )
    def list_directory_groups(
        self,
        *,
        base_dn: str,
        cookie: bytes | None = None,
        page_size: int = LDAP_PAGE_SIZE,
        member_of: DirectoryGroup | None = None,
    ) -> DirectoryGroupPage:
        """One page of the domain's security groups. With ``member_of``,
        only the direct members of that group."""
        search_filter: str = _SECURITY_GROUP_FILTER
        if member_of is not None:
            search_filter = (
                f"(&{_SECURITY_GROUP_FILTER}"
                f"(memberOf={escape_filter_chars(member_of.distinguished_name)}))"
            )
        entries, next_cookie = self._ldap_search(
            base=base_dn,
            search_filter=search_filter,
            attributes=_GROUP_ATTRIBUTES,
            cookie=cookie,
            page_size=page_size,
            target="the domain's groups",
        )
        return DirectoryGroupPage(
            groups=[
                group
                for entry in entries
                if (group := _directory_group(entry)) is not None
            ],
            cookie=next_cookie,
        )

    @source_operation(
        capabilities=(
            CredentialCapability.DOC_PERMISSION_SYNC,
            CredentialCapability.EXTERNAL_GROUP_SYNC,
        ),
        consumes=OperationConsumes.CREDENTIAL,
    )
    def find_directory_group(self, *, base_dn: str, sid: str) -> DirectoryGroup | None:
        """The domain security group with this SID. None for a SID the
        domain does not know as one, e.g. a local group of the file server. A
        distribution group is not in an access token, so it grants nothing."""
        entries, _ = self._ldap_search(
            base=base_dn,
            search_filter=(
                f"(&{_SECURITY_GROUP_FILTER}(objectSid={escape_filter_chars(sid)}))"
            ),
            attributes=_GROUP_ATTRIBUTES,
            target=f"the group {sid}",
        )
        return _directory_group(entries[0]) if entries else None

    @source_operation(
        capabilities=(
            CredentialCapability.DOC_PERMISSION_SYNC,
            CredentialCapability.EXTERNAL_GROUP_SYNC,
        ),
        consumes=OperationConsumes.CREDENTIAL,
    )
    def list_group_member_sids(
        self,
        *,
        base_dn: str,
        group_dns: Sequence[str] = (),
        primary_group_rids: Sequence[int] = (),
        cookie: bytes | None = None,
        page_size: int = LDAP_PAGE_SIZE,
    ) -> DirectorySidPage:
        """One page of the SIDs of the users that are direct members of a
        group in ``group_dns``, or whose primary group has one of
        ``primary_group_rids``. ``memberOf`` does not hold a user's primary
        group, so the caller gives both for the groups it expands."""
        terms: list[str] = [
            f"(memberOf={escape_filter_chars(dn)})" for dn in group_dns
        ] + [f"(primaryGroupID={rid})" for rid in primary_group_rids]
        if not terms:
            raise ValueError("Bug: a member search needs a group or a RID.")
        entries, next_cookie = self._ldap_search(
            base=base_dn,
            search_filter=f"(&{_USER_FILTER}(|{''.join(terms)}))",
            attributes=["objectSid"],
            cookie=cookie,
            page_size=page_size,
            target="the members of a group",
        )
        return DirectorySidPage(
            sids=[sid for entry in entries if (sid := _sid(entry)) is not None],
            cookie=next_cookie,
        )


def _resolve_addresses(host: str) -> list[str]:
    """The addresses a host name resolves to, each once."""
    try:
        resolved = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError as e:
        raise UnreachableValidationError(
            f"Onyx cannot resolve the host name '{host}': {e}"
        ) from e
    return sorted({str(info[4][0]) for info in resolved})


def _kerberos_error(error: Exception, host: str) -> Exception | None:
    """A Kerberos failure as the error an admin can act on. None for an error
    that is not from Kerberos. The libraries give no error codes that are the
    same on each platform, so the message decides."""
    if not isinstance(error, _kerberos_errors()):
        return None
    message: str = str(error)
    lowered: str = message.lower()
    if "cannot contact any kdc" in lowered or "cannot find kdc" in lowered:
        return UnreachableValidationError(
            f"Onyx cannot reach a Kerberos KDC of the realm: {message}. Set the "
            "KDC host of the credential, and open port 88 from Onyx to it. Onyx "
            "does not look for a KDC through DNS."
        )
    if "clock skew" in lowered:
        return ConnectorValidationError(
            "The clocks of Onyx and the KDC differ by more than Kerberos "
            f"allows: {message}"
        )
    if (
        "server not found in kerberos database" in lowered
        or "unknown server" in lowered
    ):
        return ConnectorValidationError(
            f"The realm has no service ticket for '{host}'. Enter the server's "
            "fully qualified DNS name, not an IP address or an alias."
        )
    return CredentialInvalidError(f"Kerberos refused the service account: {message}")


def _close_ldap(connection: LdapConnection) -> None:
    """Closes a connection that can already be broken. The failure that broke
    it is the one to report."""
    try:
        connection.unbind()
    except (LDAPException, OSError):
        logger.debug("Closing the LDAP connection failed", exc_info=True)


def _enable_keepalive(connection: Connection) -> None:
    """Makes TCP close a connection whose peer stopped answering."""
    sock: socket.socket | None = _socket(connection)
    if sock is None:
        return
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        # The timing options are Linux names. Without them the OS defaults apply.
        if sys.platform != "linux":
            return
        sock.setsockopt(
            socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, _KEEPALIVE_IDLE_SECONDS
        )
        sock.setsockopt(
            socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, _KEEPALIVE_INTERVAL_SECONDS
        )
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, _KEEPALIVE_PROBES)
    except OSError:
        logger.debug("TCP keepalive is not available", exc_info=True)
