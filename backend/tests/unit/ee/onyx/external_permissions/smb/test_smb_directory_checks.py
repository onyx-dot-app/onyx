from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

from ee.onyx.external_permissions.microsoft_utils.principal_sets import group_term
from ee.onyx.external_permissions.smb.capability_checks import (
    ACCESS_LIST_CHECK_ID,
    DIRECTORY_BIND_CHECK_ID,
    DIRECTORY_GROUP_MEMBERS_CHECK_ID,
    DIRECTORY_USERS_CHECK_ID,
    SHARE_PERMISSIONS_CHECK_ID,
    SID_RESOLUTION_CHECK_ID,
    build_smb_doc_permission_sync_checks,
    build_smb_group_sync_checks,
)
from ee.onyx.external_permissions.smb.share_access import _covers_every_user
from onyx.configs.constants import DocumentSource
from onyx.connectors.capability_checks.models import (
    CapabilityCheck,
    CapabilityCheckContext,
    CheckOutput,
)
from onyx.connectors.exceptions import (
    ConnectorValidationError,
)
from onyx.connectors.smb.models import DirectoryUser, EmailAttribute, SmbEntry
from onyx.connectors.smb.security_descriptor import (
    Ace,
    AceKind,
    SecurityDescriptor,
)
from onyx.connectors.smb.source_operations import SmbAccessDeniedError
from tests.unit.ee.onyx.external_permissions.smb.smb_fakes import (
    ALICE,
    DOMAIN_SID,
    DOMAIN_USERS,
    ENGINEERING,
    RESTRICTED,
    directory_ops,
)


def _check(check_id: str) -> CapabilityCheck:
    return next(
        check for check in build_smb_group_sync_checks() if check.check_id == check_id
    )


def _context(
    gateway: MagicMock, ldap_host: str = "dc1.corp.example.com", **config: str | bool
) -> CapabilityCheckContext:
    return CapabilityCheckContext(
        source=DocumentSource.SMB,
        credential_json={
            "smb_domain": "CORP",
            "smb_username": "svc-onyx",
            "smb_password": "secret",
            "ldap_host": ldap_host,
        },
        connector_specific_config={"host": "fs01", "share": "Plans", **config},
        source_operations=gateway,
    )


def test_bind_needs_an_ldap_host_and_names_the_domain() -> None:
    gateway = directory_ops()

    output = _check(DIRECTORY_BIND_CHECK_ID).run(_context(gateway))

    assert isinstance(output, CheckOutput)
    assert output.summary == "Signed in to DC=corp,DC=example,DC=com"
    with pytest.raises(ConnectorValidationError, match="LDAP host"):
        _check(DIRECTORY_BIND_CHECK_ID).run(_context(gateway, ldap_host=""))


def test_users_check_reports_the_share_of_users_without_an_address() -> None:
    gateway = directory_ops(
        [
            DirectoryUser(sid=f"{DOMAIN_SID}-1", mail="a@example.com", enabled=True),
            DirectoryUser(sid=f"{DOMAIN_SID}-2", enabled=True),
            DirectoryUser(sid=f"{DOMAIN_SID}-3", mail="c@example.com", enabled=False),
        ]
    )

    output = _check(DIRECTORY_USERS_CHECK_ID).run(_context(gateway))

    assert isinstance(output, CheckOutput)
    assert output.summary == "1 of the first 2 enabled users have an email address"
    assert len(output.advisories) == 1


def test_users_check_fails_when_no_user_would_get_access() -> None:
    gateway = directory_ops(
        [DirectoryUser(sid=f"{DOMAIN_SID}-1", mail="a@example.com", enabled=True)]
    )

    with pytest.raises(ConnectorValidationError, match="userPrincipalName"):
        _check(DIRECTORY_USERS_CHECK_ID).run(
            _context(gateway, email_attribute="userPrincipalName")
        )


def test_users_check_fails_when_the_domain_shows_no_enabled_user() -> None:
    # The service account is an enabled user, so it lost its read access.
    gateway = directory_ops(
        [DirectoryUser(sid=f"{DOMAIN_SID}-1", mail="a@example.com", enabled=False)]
    )

    with pytest.raises(ConnectorValidationError, match="no enabled user"):
        _check(DIRECTORY_USERS_CHECK_ID).run(_context(gateway))


def test_users_check_searches_past_a_sample_of_accounts_without_addresses() -> None:
    # The sample (two users in the fake) holds only service accounts.
    gateway = directory_ops(
        [
            DirectoryUser(sid=f"{DOMAIN_SID}-1", enabled=True),
            DirectoryUser(sid=f"{DOMAIN_SID}-2", enabled=True),
            DirectoryUser(sid=f"{DOMAIN_SID}-3", mail="c@example.com", enabled=True),
        ]
    )

    output = _check(DIRECTORY_USERS_CHECK_ID).run(_context(gateway))

    assert isinstance(output, CheckOutput)
    assert output.summary is not None and "none of the first 2" in output.summary
    assert len(output.advisories) == 1
    assert gateway.list_directory_users.call_args.kwargs["with_address"] is (
        EmailAttribute.MAIL
    )


def test_group_members_check_finds_domain_users_by_sid() -> None:
    gateway = directory_ops()

    output = _check(DIRECTORY_GROUP_MEMBERS_CHECK_ID).run(_context(gateway))

    assert isinstance(output, CheckOutput)
    assert output.summary == f"The members of {DOMAIN_SID}-513 are readable"
    assert gateway.list_group_member_sids.call_args.kwargs["group_dns"] == [
        f"CN={DOMAIN_SID}-513,DC=corp,DC=example,DC=com"
    ]
    assert gateway.list_group_member_sids.call_args.kwargs["primary_group_rids"] == [
        513
    ]
    assert gateway.find_directory_group.call_args.kwargs["sid"] == f"{DOMAIN_SID}-513"


def _doc_check(check_id: str) -> CapabilityCheck:
    return next(
        check
        for check in build_smb_doc_permission_sync_checks()
        if check.check_id == check_id
    )


def test_unreadable_share_permissions_need_an_admin_confirmation() -> None:
    gateway = directory_ops()
    gateway.read_share_security_descriptor.return_value = None

    with pytest.raises(ConnectorValidationError, match="Share Permissions Confirmed"):
        _doc_check(SHARE_PERMISSIONS_CHECK_ID).run(_context(gateway))
    output = _doc_check(SHARE_PERMISSIONS_CHECK_ID).run(
        _context(gateway, share_permissions_confirmed=True)
    )

    assert isinstance(output, CheckOutput)
    assert len(output.advisories) == 1


@pytest.mark.parametrize("sid", ["S-1-1-0", "S-1-5-11", DOMAIN_USERS])
def test_a_share_open_to_every_user_passes_without_a_confirmation(sid: str) -> None:
    gateway = directory_ops()
    gateway.read_share_security_descriptor.return_value = SecurityDescriptor(
        dacl_present=True,
        aces=[
            Ace(kind=AceKind.ALLOW, sid="S-1-5-32-544", mask=0x1F01FF),
            Ace(kind=AceKind.ALLOW, sid=sid, mask=0x1200A9),
        ],
    )

    output = _doc_check(SHARE_PERMISSIONS_CHECK_ID).run(_context(gateway))

    assert isinstance(output, CheckOutput)
    assert output.summary is not None and "NTFS permissions decide" in output.summary


def test_a_narrow_share_fails_even_when_an_admin_confirmed_it() -> None:
    gateway = directory_ops()
    gateway.read_share_security_descriptor.return_value = SecurityDescriptor(
        dacl_present=True,
        aces=[
            Ace(kind=AceKind.ALLOW, sid=ENGINEERING, mask=0x1200A9),
            Ace(kind=AceKind.ALLOW, sid=ALICE, mask=0x1200A9),
        ],
    )

    with pytest.raises(
        ConnectorValidationError, match=f"let in only {ENGINEERING}, alice@example.com"
    ):
        _doc_check(SHARE_PERMISSIONS_CHECK_ID).run(
            _context(gateway, share_permissions_confirmed=True)
        )


def test_a_share_that_denies_a_group_is_narrow() -> None:
    gateway = directory_ops()
    gateway.read_share_security_descriptor.return_value = SecurityDescriptor(
        dacl_present=True,
        aces=[
            Ace(kind=AceKind.DENY, sid=RESTRICTED, mask=0x1200A9),
            Ace(kind=AceKind.ALLOW, sid="S-1-1-0", mask=0x1200A9),
        ],
    )

    with pytest.raises(ConnectorValidationError, match=f"denies {RESTRICTED}"):
        _doc_check(SHARE_PERMISSIONS_CHECK_ID).run(_context(gateway))


def _share(gateway: MagicMock, lists: dict[str, list[Ace]]) -> None:
    """A share whose top folder holds one file per key of ``lists``."""
    changed = datetime(2026, 1, 1, tzinfo=timezone.utc)
    gateway.list_folder.return_value = [
        SmbEntry(
            name=name,
            attributes=0,
            creation_time=changed,
            last_write_time=changed,
            change_time=changed,
            size=1,
        )
        for name in lists
        if name
    ]
    gateway.read_security_descriptor.side_effect = lambda *, path: SecurityDescriptor(
        dacl_present=True, aces=lists[path]
    )


def _allow(sid: str) -> Ace:
    return Ace(kind=AceKind.ALLOW, sid=sid, mask=0x1)


def test_sid_check_reports_files_that_only_local_groups_can_read() -> None:
    gateway = directory_ops()
    _share(
        gateway,
        {
            "": [_allow(ENGINEERING)],
            "a.txt": [_allow(ENGINEERING), _allow("S-1-5-32-545")],
            "local.txt": [_allow("S-1-5-32-545")],
            "denied.txt": [
                Ace(kind=AceKind.DENY, sid="S-1-5-32-545", mask=0x1),
                _allow(ENGINEERING),
            ],
        },
    )

    output = _doc_check(SID_RESOLUTION_CHECK_ID).run(_context(gateway))

    assert isinstance(output, CheckOutput)
    assert output.summary == (
        "2 of 4 sampled access lists resolve to domain users or groups"
    )
    messages = " ".join(advisory.message for advisory in output.advisories)
    assert "S-1-5-32-545" in messages
    assert "local.txt" in messages and "denied.txt" in messages


def test_sid_check_fails_when_no_sampled_file_would_be_visible() -> None:
    gateway = directory_ops()
    _share(
        gateway,
        {"": [_allow("S-1-5-32-545")], "a.txt": [_allow("S-1-5-32-545")]},
    )

    with pytest.raises(ConnectorValidationError, match="S-1-5-32-545"):
        _doc_check(SID_RESOLUTION_CHECK_ID).run(_context(gateway))


def _refuse(gateway: MagicMock, *refused: str) -> None:
    """The service account may not read the access lists of ``refused``."""
    read = gateway.read_security_descriptor.side_effect

    def _read(*, path: str) -> SecurityDescriptor:
        if path in refused:
            raise SmbAccessDeniedError(f"Access to {path} is denied.")
        return read(path=path)

    gateway.read_security_descriptor.side_effect = _read


def test_sid_check_reports_lists_that_grant_no_one_and_lists_it_cannot_read() -> None:
    gateway = directory_ops()
    _share(
        gateway,
        {
            "": [_allow(ENGINEERING)],
            "a.txt": [_allow(ENGINEERING)],
            "nobody.txt": [],
            "secret.txt": [_allow(ENGINEERING)],
        },
    )
    _refuse(gateway, "secret.txt")

    output = _doc_check(SID_RESOLUTION_CHECK_ID).run(_context(gateway))

    assert isinstance(output, CheckOutput)
    assert output.summary == (
        "2 of 3 sampled access lists resolve to domain users or groups"
    )
    messages = " ".join(advisory.message for advisory in output.advisories)
    assert "nobody.txt" in messages and "secret.txt" in messages


def test_sid_check_fails_when_no_sampled_list_grants_anyone() -> None:
    gateway = directory_ops()
    _share(gateway, {"": [], "a.txt": []})

    with pytest.raises(ConnectorValidationError, match="no known principal"):
        _doc_check(SID_RESOLUTION_CHECK_ID).run(_context(gateway))


def test_access_list_check_passes_when_a_later_entry_is_readable() -> None:
    gateway = directory_ops()
    _share(
        gateway,
        {"": [_allow(ENGINEERING)], "a.txt": [], "b.txt": [], "c.txt": []},
    )
    _refuse(gateway, "a.txt", "b.txt")

    output = _doc_check(ACCESS_LIST_CHECK_ID).run(_context(gateway))

    assert isinstance(output, CheckOutput)
    assert [advisory.message for advisory in output.advisories] == [
        "The access lists of 2 sampled files and folders could not be read, "
        "e.g. a.txt. Those files stay private."
    ]


def test_access_list_check_fails_when_no_entry_is_readable() -> None:
    gateway = directory_ops()
    _share(gateway, {"": [_allow(ENGINEERING)], "a.txt": [], "b.txt": []})
    _refuse(gateway, "a.txt", "b.txt")

    with pytest.raises(ConnectorValidationError, match="2 sampled files"):
        _doc_check(ACCESS_LIST_CHECK_ID).run(_context(gateway))


def test_a_share_for_domain_users_is_open_only_while_every_user_is_a_member() -> None:
    """An admin can take a user out of Domain Users."""
    directory = MagicMock()
    directory.all_users.return_value = frozenset({ALICE, "S-1-5-21-1-2-3-1102"})
    domain_users = frozenset({group_term(DOMAIN_USERS)})

    directory.group_members.return_value = frozenset({ALICE, "S-1-5-21-1-2-3-1102"})
    assert _covers_every_user(domain_users, directory)
    directory.group_members.return_value = frozenset({ALICE})
    assert not _covers_every_user(domain_users, directory)
