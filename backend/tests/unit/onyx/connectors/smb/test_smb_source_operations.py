import socket
from collections.abc import Generator
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest
from smbprotocol.exceptions import SMBConnectionClosed, SMBException, SMBOSError
from smbprotocol.header import Commands, NtStatus, Smb2Flags
from smbprotocol.transport import Tcp

from onyx.configs.constants import DocumentSource
from onyx.connectors.credentials_provider import OnyxStaticCredentialsProvider
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialInvalidError,
    UnreachableValidationError,
)
from onyx.connectors.smb import source_operations
from onyx.connectors.smb.models import DirectoryGroup
from onyx.connectors.smb.source_operations import (
    STATUS_ACCESS_DENIED,
    DirectoryRequestError,
    SmbAccessDeniedError,
    SmbNotFoundError,
    SmbRequestError,
    SmbSourceOperations,
    validate_network_host,
)
from onyx.server.security.models import SSRFProtectionLevel

_OBJECT_NAME_NOT_FOUND = 0xC0000034
_LOGON_FAILURE = 0xC000006D


def _gateway(**config: object) -> SmbSourceOperations:
    return SmbSourceOperations(
        credentials_provider=OnyxStaticCredentialsProvider(
            None,
            DocumentSource.SMB.value,
            {"smb_domain": "CORP", "smb_username": "svc", "smb_password": "secret"},
        ),
        connector_specific_config={"host": "fs01", "share": "Plans", **config},
    )


@pytest.fixture
def register() -> Generator[MagicMock, None, None]:
    """``smbclient.register_session``, which returns a signed-in SMB 3.1.1
    session, behind a host that passed the network policy."""
    session = MagicMock()
    session.connection.dialect = 0x311
    session.connection.transport._sock = None
    with (
        patch.object(source_operations, "validate_network_host"),
        patch.object(
            source_operations.smbclient, "register_session", return_value=session
        ) as register_session,
    ):
        yield register_session


def test_session_requires_signing_ntlm_and_encryption_by_default(
    register: MagicMock,
) -> None:
    _gateway().connect()

    assert register.call_args.args == ("fs01",)
    kwargs = register.call_args.kwargs
    assert kwargs["username"] == "CORP\\svc"
    assert kwargs["require_signing"] is True
    assert kwargs["encrypt"] is True
    assert kwargs["auth_protocol"] == "ntlm"
    assert kwargs["port"] == 445


def test_encryption_can_be_left_to_the_server(register: MagicMock) -> None:
    register.return_value.encrypt_data = False
    register.return_value.signing_required = True

    info = _gateway(require_encryption=False).connect()

    assert register.call_args.kwargs["encrypt"] is None
    assert info.encrypted is False and info.signing_required is True


def _negotiated(dialect: int) -> MagicMock:
    connection = MagicMock(dialect=dialect, session_table={})
    connection.transport._sock.getpeername.return_value = ("10.0.0.5", 445)
    return connection


def test_each_server_below_smb_2_1_is_refused_before_the_sign_in() -> None:
    """Also a DFS referral target, which smbclient stores in the same cache."""
    cache = source_operations._PolicedConnectionCache()
    connection = _negotiated(0x202)

    with (
        patch.object(source_operations, "validate_network_host"),
        pytest.raises(ConnectorValidationError, match="SMB 2.1 or later"),
    ):
        cache["fs02:445"] = connection

    connection.disconnect.assert_called_once()
    assert not cache


def _header(*, signed: bool, command: int = 0x0008, status: int = 0) -> dict:
    flags = MagicMock()
    flags.has_flag.side_effect = lambda flag: (
        signed and flag == Smb2Flags.SMB2_FLAGS_SIGNED
    )
    return {
        "command": MagicMock(get_value=lambda: command),
        "status": MagicMock(get_value=lambda: status),
        "message_id": MagicMock(get_value=lambda: 7),
        "flags": flags,
    }


@pytest.mark.parametrize(
    "encrypted, header, refused",
    [
        (False, _header(signed=False), "without a signature"),
        (True, _header(signed=True), "without encryption"),
        (False, _header(signed=True), None),
        # An interim response and the sign-in itself are never signed.
        (False, _header(signed=False, status=NtStatus.STATUS_PENDING), None),
        (False, _header(signed=False, command=Commands.SMB2_SESSION_SETUP), None),
    ],
)
def test_a_response_must_be_signed_or_encrypted_as_the_session_requires(
    encrypted: bool, header: dict, refused: str | None
) -> None:
    connection = _negotiated(0x311)
    connection.session_table[1] = MagicMock(
        encrypt_data=encrypted, signing_required=not encrypted
    )
    original = connection.verify_signature
    with patch.object(source_operations, "validate_network_host"):
        source_operations._PolicedConnectionCache()["fs01:445"] = connection

    if refused:
        with pytest.raises(SMBException, match=refused):
            connection.verify_signature(header, 1)
        original.assert_not_called()
    else:
        connection.verify_signature(header, 1)
        original.assert_called_once_with(header, 1, False)


def test_a_failed_session_does_not_stay_in_the_cache(register: MagicMock) -> None:
    """smbclient keeps a session whose encryption setup failed. Reusing it
    would send data in the clear."""
    gateway = _gateway()
    register.side_effect = SMBException("SMB encryption is required")

    with (
        patch.object(source_operations, "_close_connections") as close,
        pytest.raises(ConnectorValidationError, match="encryption"),
    ):
        gateway.connect()

    close.assert_called()


def test_a_session_that_is_not_encrypted_is_refused_when_encryption_is_required(
    register: MagicMock,
) -> None:
    register.return_value.encrypt_data = None

    with (
        patch.object(source_operations, "_close_connections") as close,
        pytest.raises(ConnectorValidationError, match="did not encrypt"),
    ):
        _gateway().connect()

    close.assert_called()


def test_each_gateway_has_its_own_session_lock() -> None:
    first, second = _gateway(), _gateway()
    lock = first._session_lock

    assert first._session_lock is lock
    assert second._session_lock is not lock


@pytest.mark.parametrize(
    "raised, expected",
    [
        (SMBOSError(_LOGON_FAILURE, "x"), CredentialInvalidError),
        (SMBOSError(STATUS_ACCESS_DENIED, "x"), SmbAccessDeniedError),
        (SMBOSError(_OBJECT_NAME_NOT_FOUND, "x"), SmbNotFoundError),
        (ValueError("Failed to connect to 'fs01:445'"), UnreachableValidationError),
    ],
)
def test_server_errors_map_to_what_the_walk_acts_on(
    register: MagicMock,  # noqa: ARG001
    raised: Exception,
    expected: type[Exception],
) -> None:
    with (
        patch.object(source_operations.smbclient, "scandir", side_effect=raised),
        pytest.raises(expected),
    ):
        _gateway().list_folder(path="Projects")


def test_a_missing_share_root_reads_as_a_missing_share(
    register: MagicMock,  # noqa: ARG001
) -> None:
    with (
        patch.object(
            source_operations.smbclient,
            "scandir",
            side_effect=SMBOSError(_OBJECT_NAME_NOT_FOUND, "x"),
        ),
        pytest.raises(ConnectorValidationError, match="share 'Plans' does not exist"),
    ):
        _gateway().list_folder(path="")


def test_a_closed_connection_is_made_again_once(
    register: MagicMock,  # noqa: ARG001
) -> None:
    with patch.object(
        source_operations.smbclient,
        "scandir",
        side_effect=[SMBConnectionClosed("closed"), iter([])],
    ) as scandir:
        assert _gateway().list_folder(path="Projects") == []

    assert scandir.call_count == 2


def test_a_referral_to_a_refused_server_gets_no_connection_and_no_sign_in() -> None:
    """smbclient follows a DFS referral with the same account and the same
    connection cache."""

    def policy(host: str, role: str) -> None:  # noqa: ARG001
        if host != "fs01":
            raise ConnectorValidationError(f"{host} is refused")

    cache = source_operations._PolicedConnectionCache()
    with (
        patch.object(source_operations, "validate_network_host", side_effect=policy),
        patch("smbclient._pool.Connection") as connection_class,
        patch("smbclient._pool.Session") as session_class,
        pytest.raises(ConnectorValidationError, match="internal is refused"),
    ):
        source_operations.smbclient.register_session(
            "internal", username="CORP\\svc", password="secret", connection_cache=cache
        )

    connection_class.assert_not_called()
    session_class.assert_not_called()


def test_a_name_that_resolved_to_a_refused_address_gets_no_sign_in() -> None:
    """DNS rebinding: the name passes the policy, the address it then
    connects to does not."""

    def policy(host: str, role: str) -> None:  # noqa: ARG001
        if host == "10.0.0.5":
            raise ConnectorValidationError("10.0.0.5 is refused")

    cache = source_operations._PolicedConnectionCache()
    with (
        patch.object(source_operations, "validate_network_host", side_effect=policy),
        patch("smbclient._pool.Connection") as connection_class,
        patch("smbclient._pool.Session") as session_class,
        pytest.raises(ConnectorValidationError, match="10.0.0.5 is refused"),
    ):
        connection = connection_class.return_value
        connection.transport._sock.getpeername.return_value = ("10.0.0.5", 445)
        source_operations.smbclient.register_session(
            "fs01", username="CORP\\svc", password="secret", connection_cache=cache
        )

    connection.disconnect.assert_called_once()
    session_class.assert_not_called()
    assert not cache


def test_the_file_server_is_refused_on_a_multi_tenant_deployment() -> None:
    with (
        patch.object(source_operations, "MULTI_TENANT", True),
        pytest.raises(ConnectorValidationError, match="self-hosted"),
    ):
        validate_network_host("fs01.corp.example.com", "file server")


@pytest.mark.parametrize(
    "level, reachable",
    [
        (SSRFProtectionLevel.VALIDATE_ALL, False),
        (SSRFProtectionLevel.VALIDATE_LLM, True),
    ],
)
def test_a_private_host_follows_the_ssrf_protection_level(
    level: SSRFProtectionLevel, reachable: bool
) -> None:
    settings = MagicMock(ssrf_protection_level=level)
    with patch.object(
        source_operations, "get_security_settings", return_value=settings
    ):
        if reachable:
            validate_network_host("10.1.2.3", "file server")
            return
        with pytest.raises(ConnectorValidationError, match="SSRF protection level"):
            validate_network_host("10.1.2.3", "file server")


def test_cloud_metadata_is_never_reachable() -> None:
    settings = MagicMock(ssrf_protection_level=SSRFProtectionLevel.DISABLED)
    with (
        patch.object(source_operations, "get_security_settings", return_value=settings),
        pytest.raises(ConnectorValidationError),
    ):
        validate_network_host("169.254.169.254", "file server")


def test_a_folder_over_the_entry_limit_names_the_folder(register: MagicMock) -> None:  # noqa: ARG001
    changed = datetime(2026, 1, 1, tzinfo=timezone.utc)
    entry = MagicMock()
    entry.name = "x.txt"
    entry.smb_info.file_attributes = 0
    entry.smb_info.creation_time = changed
    entry.smb_info.last_write_time = changed
    entry.smb_info.change_time = changed
    entry.smb_info.end_of_file = 1
    with (
        patch.object(source_operations, "MAX_FOLDER_ENTRIES", 2),
        patch.object(
            source_operations.smbclient, "scandir", return_value=iter([entry] * 3)
        ),
        pytest.raises(ConnectorValidationError, match="Projects.*excluded folders"),
    ):
        _gateway().list_folder(path="Projects")


def test_the_socket_accessor_reads_smbprotocols_transport() -> None:
    """smbprotocol has no public handle to its socket. This fails if the
    pinned version renames the attribute."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        transport = Tcp("127.0.0.1", server.getsockname()[1], timeout=5)
        transport.connect()
        try:
            connection = MagicMock(transport=transport)
            assert source_operations._peer_address(connection) == "127.0.0.1"
        finally:
            transport.close()


def test_a_file_replaced_by_a_link_after_the_listing_is_not_read(
    register: MagicMock,  # noqa: ARG001
) -> None:
    opened = MagicMock()
    opened.__enter__.return_value.raw.fd.file_attributes = 0x400
    with (
        patch.object(
            source_operations.smbclient, "open_file", return_value=opened
        ) as open_file,
        pytest.raises(SmbNotFoundError, match="now a link"),
    ):
        _gateway().read_file(path="plan.txt", max_bytes=100)

    assert open_file.call_args.kwargs["create_options"] & 0x00200000


_ALICE_ENTRY: dict[str, object] = {
    "type": "searchResEntry",
    "dn": "CN=Alice,DC=corp",
    # S-1-5-21-1-2-3-1101
    "raw_attributes": {
        "objectSid": [
            bytes.fromhex("0105000000000005150000000100000002000000030000004d040000")
        ]
    },
}
_ENGINEERING = DirectoryGroup(
    sid="S-1-5-21-1-2-3-2001", distinguished_name="CN=Engineering,DC=corp"
)


def _ldap_gateway(result: dict[str, object]) -> tuple[SmbSourceOperations, MagicMock]:
    """A gateway whose LDAP connection answers each search with ``result``
    and one user."""
    gateway = _gateway()
    connection = MagicMock()
    connection.search.return_value = (True, result, [_ALICE_ENTRY], None)
    gateway._ldap_connection = connection
    return gateway, connection


def test_a_member_search_matches_direct_members_and_primary_group_rids() -> None:
    gateway, connection = _ldap_gateway({"result": 0, "controls": {}})

    page = gateway.list_group_member_sids(
        base_dn="DC=corp",
        group_dns=[_ENGINEERING.distinguished_name],
        primary_group_rids=[513, 2001],
    )

    assert page.sids == ["S-1-5-21-1-2-3-1101"] and page.cookie is None
    search_filter: str = connection.search.call_args.args[1]
    assert "(primaryGroupID=513)(primaryGroupID=2001)" in search_filter
    # Direct members only: a chain rule would pass through distribution groups.
    assert "(memberOf=CN=Engineering,DC=corp)" in search_filter
    assert "1.2.840.113556.1.4.1941" not in search_filter


def test_nested_groups_are_listed_one_level_at_a_time_and_security_only() -> None:
    gateway, connection = _ldap_gateway({"result": 0, "controls": {}})
    connection.search.return_value = (True, {"result": 0}, [], None)

    gateway.list_directory_groups(base_dn="DC=corp", member_of=_ENGINEERING)

    search_filter: str = connection.search.call_args.args[1]
    assert "(memberOf=CN=Engineering,DC=corp)" in search_filter
    assert "(groupType:1.2.840.113556.1.4.803:=2147483648)" in search_filter


@pytest.mark.parametrize("code", [3, 4, 10])
def test_an_incomplete_ldap_answer_is_an_error_not_a_short_listing(code: int) -> None:
    # ldap3 does not raise for timeLimitExceeded, sizeLimitExceeded or referral.
    gateway, _ = _ldap_gateway({"result": code, "description": "limit"})

    with pytest.raises(DirectoryRequestError, match="incomplete"):
        gateway.list_group_member_sids(
            base_dn="DC=corp", group_dns=[_ENGINEERING.distinguished_name]
        )


def test_a_malformed_access_list_is_a_server_error_not_a_lost_connection() -> None:
    gateway = _gateway()

    with (
        patch.object(gateway, "_call", return_value=b"\x01"),
        patch.object(source_operations, "_close_connections") as close,
        pytest.raises(SmbRequestError, match="malformed"),
    ):
        gateway.read_security_descriptor(path="plan.txt")

    close.assert_not_called()


def test_a_server_without_the_srvsvc_pipe_falls_back_to_the_confirmation(
    register: MagicMock,  # noqa: ARG001
) -> None:
    with patch.object(
        source_operations.smbclient,
        "open_file",
        side_effect=SMBOSError(_OBJECT_NAME_NOT_FOUND, "srvsvc"),
    ):
        assert _gateway().read_share_security_descriptor() is None
