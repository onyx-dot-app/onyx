"""Windows file share gateway: every SMB call lives here.

The connector reads one share of one file server with a domain service
account. The session never uses SMB 1, needs SMB 2.1 or later, and requires
signing. Encryption is required unless the connector config turns it off.

``smbclient`` keeps sessions in a connection cache. Each gateway has its own,
so two credentials for one server never share a session.
"""

import os
import socket
import sys
import threading
import weakref
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any, ClassVar, TypeVar, cast

import smbclient
from pydantic import ValidationError
from smbclient._io import SMBRawIO
from smbprotocol.connection import Connection
from smbprotocol.exceptions import (
    SMBAuthenticationError,
    SMBConnectionClosed,
    SMBException,
    SMBOSError,
    SMBResponseException,
)
from smbprotocol.header import Commands, NtStatus, Smb2Flags
from smbprotocol.open import CreateOptions
from smbprotocol.session import Session

from onyx.configs.constants import DocumentSource
from onyx.connectors.capabilities import CredentialCapability
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialInvalidError,
    InsufficientPermissionsError,
    SourceApiError,
    UnreachableValidationError,
)
from onyx.connectors.smb.config import (
    DEFAULT_SMB_PORT,
    SmbConnectorConfig,
    SmbCredentialBinding,
)
from onyx.connectors.smb.models import (
    FILE_ATTRIBUTE_REPARSE_POINT,
    SmbCredentials,
    SmbEntry,
    SmbFile,
    SmbSessionInfo,
)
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

T = TypeVar("T")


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


class SmbSourceOperations(SourceOperations):
    source = DocumentSource.SMB
    sdk_modules = ("smbclient", "smbprotocol", "spnego")
    config_keys = frozenset(
        {CONFIG_HOST, CONFIG_SHARE, CONFIG_PORT, CONFIG_REQUIRE_ENCRYPTION}
    )

    # Guards the creation of each gateway's own lock. Gateways do not define
    # __init__, so the lock is made on first use.
    _lock_guard: ClassVar[threading.Lock] = threading.Lock()
    _connection_cache: dict[str, Connection] | None = None
    _validated_host: str | None = None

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
        return {
            "username": credentials.account_name,
            "password": credentials.smb_password,
            "port": self._port(),
            # None lets the server decide.
            "encrypt": True if self._require_encryption() else None,
            "connection_timeout": _CONNECTION_TIMEOUT_SECONDS,
            "connection_cache": self._cache(),
            "auth_protocol": credentials.authentication_method.value,
            "require_signing": True,
        }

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
            except (SMBException, OSError, ValueError) as e:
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
