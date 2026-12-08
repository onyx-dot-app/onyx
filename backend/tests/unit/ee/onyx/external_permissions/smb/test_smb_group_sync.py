import time
from unittest.mock import MagicMock, patch

import pytest

from ee.onyx.connectors import perm_sync_valid
from ee.onyx.external_permissions.microsoft_utils.exclusion_groups import (
    exclusion_group_emails,
)
from ee.onyx.external_permissions.microsoft_utils.principal_sets import (
    everyone_term,
    group_term,
)
from ee.onyx.external_permissions.smb import directory as directory_module
from ee.onyx.external_permissions.smb.capability_checks import (
    ACCESS_LIST_CHECK_ID,
    SID_RESOLUTION_CHECK_ID,
)
from ee.onyx.external_permissions.smb.directory import ActiveDirectory, user_email
from ee.onyx.external_permissions.smb.exclusion_groups import (
    exclusion_group_id,
    parse_exclusion_group_id,
)
from ee.onyx.external_permissions.smb.group_sync import domain_groups
from onyx.connectors.smb.models import DirectoryUser, EmailAttribute
from onyx.connectors.smb.sid import (
    MalformedSidError,
    domain_sid_of,
    rid_of,
    sid_from_bytes,
)
from tests.unit.ee.onyx.external_permissions.smb.smb_fakes import (
    ALICE,
    BOB,
    CAROL,
    DISABLED_DAVE,
    DOMAIN_SID,
    DOMAIN_USERS,
    ENGINEERING,
    MAILING_LIST,
    PROJECT,
    RESTRICTED,
    SERVICE,
    STAFF,
    directory_ops,
)

LOCAL_GROUP = "S-1-5-32-545"


def _groups(
    exclusion_group_ids: set[str] | None = None,
    email_attribute: EmailAttribute = EmailAttribute.MAIL,
) -> dict[str, list[str]]:
    return {
        group.id: group.user_emails
        for group in domain_groups(
            directory_ops(),
            email_attribute,
            exclusion_group_ids or set(),
            time.monotonic() + 60,
        )
    }


def test_group_sync_yields_bare_sids_with_lowercase_emails() -> None:
    groups = _groups()

    assert groups[ENGINEERING] == ["alice@example.com", "bob@example.com"]
    # A disabled account cannot sign in, so it is in no group.
    assert groups[RESTRICTED] == ["carol@example.com"]


def test_the_everyone_group_holds_each_enabled_user_and_is_scoped_to_the_domain() -> (
    None
):
    groups = _groups()

    assert groups[f"ad_domain_everyone:{DOMAIN_SID}"] == [
        "alice@example.com",
        "bob@example.com",
        "carol@example.com",
        "svc@corp.example.com",
    ]


def test_the_email_attribute_option_reads_only_the_user_principal_name() -> None:
    groups = _groups(email_attribute=EmailAttribute.USER_PRINCIPAL_NAME)

    # Bob has no user principal name, so he maps to nobody.
    assert groups[ENGINEERING] == ["alice@corp"]


def test_an_exclusion_group_syncs_its_base_minus_the_excluded() -> None:
    domain_minus_group = exclusion_group_id(
        everyone_term(excluded_groups=[RESTRICTED]), DOMAIN_SID
    )
    group_minus_user = exclusion_group_id(
        group_term(ENGINEERING, excluded_users=[BOB]), DOMAIN_SID
    )

    groups = _groups({domain_minus_group, group_minus_user, "ad_except:garbage"})

    assert groups[domain_minus_group] == [
        "alice@example.com",
        "bob@example.com",
        "svc@corp.example.com",
    ]
    assert groups[group_minus_user] == ["alice@example.com"]
    assert "ad_except:garbage" not in groups


def test_an_exclusion_group_id_survives_the_lowercase_storage_round_trip() -> None:
    term = group_term(ENGINEERING, excluded_users=[ALICE], excluded_groups=[RESTRICTED])

    stored = exclusion_group_id(term, DOMAIN_SID)

    assert stored == stored.lower()
    assert parse_exclusion_group_id(stored, DOMAIN_SID) == term
    assert parse_exclusion_group_id(stored, "S-1-5-21-9-9-9") == term
    # A whole-domain term belongs to one domain only.
    everyone = exclusion_group_id(everyone_term(excluded_users=[CAROL]), DOMAIN_SID)
    assert parse_exclusion_group_id(everyone, "S-1-5-21-9-9-9") is None


def test_a_sid_the_domain_does_not_know_is_a_group_of_nobody() -> None:
    ops = directory_ops()
    directory = ActiveDirectory(ops, EmailAttribute.MAIL)

    assert directory.group(LOCAL_GROUP) is None
    assert directory.group_members(LOCAL_GROUP) == frozenset()
    assert not directory.is_user(LOCAL_GROUP)
    assert directory.is_user(ALICE.lower())


def test_the_directory_reads_users_and_each_group_once() -> None:
    ops = directory_ops()
    directory = ActiveDirectory(ops, EmailAttribute.MAIL)

    for _ in range(3):
        directory.all_users()
        directory.group_members(DOMAIN_USERS)

    assert ops.list_directory_users.call_count == 3  # five users, two per page
    assert ops.list_group_member_sids.call_count == 1


def test_group_sync_stops_at_the_permission_sync_timeout() -> None:
    with pytest.raises(RuntimeError, match="timeout"):
        list(
            domain_groups(
                directory_ops(), EmailAttribute.MAIL, set(), time.monotonic() - 1
            )
        )


def test_each_directory_page_checks_the_deadline() -> None:
    ops = directory_ops()
    directory = ActiveDirectory(ops, EmailAttribute.MAIL, time.monotonic() - 1)

    with pytest.raises(RuntimeError, match="timeout"):
        directory.all_users()
    with pytest.raises(RuntimeError, match="timeout"):
        directory.group_members(ENGINEERING)
    ops.list_directory_users.assert_not_called()
    ops.list_group_member_sids.assert_not_called()


def test_a_group_holds_the_users_whose_primary_group_is_nested_in_it() -> None:
    # Every user has Domain Users as primary group, and Staff holds Domain
    # Users. memberOf names neither link.
    directory = ActiveDirectory(directory_ops(), EmailAttribute.MAIL)

    assert directory.group_members(STAFF) == {
        ALICE,
        BOB,
        CAROL,
        DISABLED_DAVE,
        SERVICE,
    }
    # A deny on Staff removes every user of the domain.
    assert (
        exclusion_group_emails(everyone_term(excluded_groups=[STAFF]), directory)
        == set()
    )


def test_a_group_reached_only_through_a_distribution_group_grants_nothing() -> None:
    # Project holds Engineering (a security group) and a distribution group
    # with Carol. An access token holds only security groups.
    directory = ActiveDirectory(directory_ops(), EmailAttribute.MAIL)

    assert directory.group_members(PROJECT) == {ALICE, BOB}
    # The distribution group itself is no group of the domain's access.
    assert directory.group(MAILING_LIST) is None


def test_an_address_shared_with_an_excluded_user_is_never_granted() -> None:
    twin = f"{DOMAIN_SID}-1201"
    users = [
        DirectoryUser(sid=ALICE, mail="alice@example.com", enabled=True),
        DirectoryUser(sid=twin, mail="Alice@Example.com", enabled=True),
        DirectoryUser(sid=BOB, mail="bob@example.com", enabled=True),
    ]
    directory = ActiveDirectory(directory_ops(users), EmailAttribute.MAIL)

    emails = exclusion_group_emails(everyone_term(excluded_users=[twin]), directory)

    # Alice's account is not excluded, but Onyx cannot tell it from the twin.
    assert emails == {"bob@example.com"}


def test_many_primary_group_rids_are_searched_in_more_than_one_filter() -> None:
    ops = directory_ops()
    directory = ActiveDirectory(ops, EmailAttribute.MAIL)

    with patch.object(directory_module, "MAX_MEMBER_FILTER_TERMS", 1):
        members = directory.group_members(STAFF)

    assert members == {ALICE, BOB, CAROL, DISABLED_DAVE, SERVICE}
    calls = ops.list_group_member_sids.call_args_list
    assert [len(call.kwargs["group_dns"]) for call in calls] == [1, 1, 0, 0]
    assert [call.kwargs["primary_group_rids"] for call in calls] == [
        [],
        [],
        [513],
        [2003],
    ]


def test_group_sync_does_not_look_up_the_groups_it_listed() -> None:
    ops = directory_ops()

    list(domain_groups(ops, EmailAttribute.MAIL, set(), time.monotonic() + 60))

    ops.find_directory_group.assert_not_called()


def test_sid_bytes_parse_to_the_string_form() -> None:
    # S-1-5-21-1-2-3-513
    data = bytes.fromhex("01050000000000051500000001000000020000000300000001020000")

    assert sid_from_bytes(data) == "S-1-5-21-1-2-3-513"
    assert sid_from_bytes(b"\x00" + data, offset=1) == "S-1-5-21-1-2-3-513"
    assert domain_sid_of("S-1-5-21-1-2-3-513") == "S-1-5-21-1-2-3"
    assert domain_sid_of("S-1-5-32-545") is None
    assert rid_of("S-1-5-21-1-2-3-513") == 513
    with pytest.raises(MalformedSidError):
        sid_from_bytes(data[:-2])


def test_a_mail_of_only_spaces_falls_back_to_the_user_principal_name() -> None:
    user = DirectoryUser(
        sid="S-1-5-21-1-2-3-9", mail="  ", user_principal_name="Erin@Corp", enabled=True
    )

    assert user_email(user, EmailAttribute.MAIL) == "erin@corp"


def test_group_sync_validates_the_directory_and_not_the_sampled_files() -> None:
    """A sample of files that turned private must not stop the refresh of
    group memberships."""
    group_check = MagicMock()
    with (
        patch.object(perm_sync_valid, "smb_check_context"),
        patch.object(
            perm_sync_valid,
            "build_smb_group_sync_checks",
            return_value=[group_check],
        ),
        patch.object(
            perm_sync_valid,
            "build_smb_doc_permission_sync_checks",
            side_effect=AssertionError("file checks ran"),
        ),
    ):
        perm_sync_valid.validate_smb_group_sync(MagicMock())

    group_check.run.assert_called_once()


def test_the_sync_gate_leaves_out_the_sid_check() -> None:
    """Files whose readers Onyx cannot name get no access from the sync, so
    that check must not stop the sync."""
    sid_check = MagicMock(check_id=SID_RESOLUTION_CHECK_ID)
    access_check = MagicMock(check_id=ACCESS_LIST_CHECK_ID)
    with (
        patch.object(perm_sync_valid, "smb_check_context"),
        patch.object(
            perm_sync_valid,
            "build_smb_doc_permission_sync_checks",
            return_value=[sid_check, access_check],
        ),
        patch.object(perm_sync_valid, "build_smb_group_sync_checks", return_value=[]),
    ):
        perm_sync_valid.validate_smb_perm_sync(MagicMock())

    sid_check.run.assert_not_called()
    access_check.run.assert_called_once()
