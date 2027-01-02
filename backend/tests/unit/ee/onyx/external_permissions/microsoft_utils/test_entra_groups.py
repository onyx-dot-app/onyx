"""Entra group expansion and enumeration shared by the Microsoft perm-sync paths."""

from unittest.mock import MagicMock, patch

import pytest

from ee.onyx.external_permissions.microsoft_utils.entra_groups import (
    EntraGroupExpansions,
    ResolvedEntraGroup,
    expand_entra_group,
    list_nested_entra_groups,
    normalize_email,
    resolve_entra_group_id,
)
from onyx.connectors.microsoft_utils.entra import EntraGroup
from onyx.connectors.microsoft_utils.models import (
    EntraMember,
    EntraMemberKind,
)
from tests.unit.onyx.connectors.microsoft_utils.fake_sharepoint_reader import (
    FakeSharepointReader,
)

MODULE = "ee.onyx.external_permissions.microsoft_utils.entra_groups"
PRINCIPALS = "onyx.connectors.microsoft_utils.sharepoint_principals"
GROUP_ID = "11111111-1111-1111-1111-111111111111"
NESTED_GROUP_ID = "22222222-2222-2222-2222-222222222222"


def test_normalize_email_strips_onmicrosoft() -> None:
    assert normalize_email("user@contoso.onmicrosoft.com") == "user@contoso.com"


def test_normalize_email_noop_for_normal_domain() -> None:
    assert normalize_email("user@contoso.com") == "user@contoso.com"


@patch(f"{PRINCIPALS}.find_group_id_by_name", return_value=None)
def test_unresolved_group_has_no_id(_mock_find: MagicMock) -> None:
    assert resolve_entra_group_id(MagicMock(), "Engineering") is None


def test_failed_name_lookup_resolves_to_none() -> None:
    reader = MagicMock()
    reader.find_entra_group_id.side_effect = RuntimeError("Graph is down")

    assert resolve_entra_group_id(reader, "Engineering") is None


def test_group_is_named_by_its_id() -> None:
    reader = FakeSharepointReader(entra_group_ids={"Engineering": GROUP_ID})

    assert resolve_entra_group_id(reader, "Engineering") == GROUP_ID


def test_expand_collects_member_emails() -> None:
    reader = FakeSharepointReader(
        entra_members={
            GROUP_ID: [
                EntraMember(
                    kind=EntraMemberKind.USER,
                    id="u1",
                    user_principal_name="member@contoso.onmicrosoft.com",
                ),
                EntraMember(kind=EntraMemberKind.USER, id="u2", mail="bob@contoso.com"),
                EntraMember(kind=EntraMemberKind.UNKNOWN, id="d1"),
            ]
        }
    )

    groups, user_emails = expand_entra_group(reader, GROUP_ID)

    assert groups == set()
    assert user_emails == {"member@contoso.com", "bob@contoso.com"}


def test_expand_names_nested_groups_by_id() -> None:
    reader = FakeSharepointReader(
        entra_members={
            GROUP_ID: [
                EntraMember(
                    kind=EntraMemberKind.GROUP,
                    id=NESTED_GROUP_ID,
                    display_name="Nested",
                ),
                EntraMember(kind=EntraMemberKind.GROUP, id="nameless"),
            ]
        }
    )

    groups, user_emails = expand_entra_group(reader, GROUP_ID)

    assert groups == {
        ResolvedEntraGroup(id=NESTED_GROUP_ID),
        ResolvedEntraGroup(id="nameless"),
    }
    assert user_emails == set()


def test_expand_by_display_name_looks_the_group_up() -> None:
    reader = FakeSharepointReader(entra_group_ids={"Engineering": GROUP_ID})

    expand_entra_group(reader, "Engineering")

    assert reader.operations() == ["find_entra_group_id", "list_entra_group_members"]


def test_nested_groups_are_named_by_id() -> None:
    reader = FakeSharepointReader(
        nested_entra_groups={
            GROUP_ID: [EntraGroup(id=NESTED_GROUP_ID, displayName="Platform")]
        }
    )

    groups = list_nested_entra_groups(reader, GROUP_ID)

    assert groups == {ResolvedEntraGroup(id=NESTED_GROUP_ID)}
    assert "list_entra_group_members" not in reader.operations()


def _user(email: str) -> EntraMember:
    return EntraMember(kind=EntraMemberKind.USER, id=email, mail=email)


def test_a_run_reads_the_members_of_a_group_once() -> None:
    reader = FakeSharepointReader(
        entra_members={
            GROUP_ID: [
                _user("ada@contoso.com"),
                EntraMember(kind=EntraMemberKind.GROUP, id=NESTED_GROUP_ID),
            ]
        }
    )
    expansions = EntraGroupExpansions()

    first = expand_entra_group(reader, GROUP_ID, expansions)
    expected = ({ResolvedEntraGroup(id=NESTED_GROUP_ID)}, {"ada@contoso.com"})
    assert first == expected
    # A caller that changes its answer does not change the next one.
    first[1].add("eve@contoso.com")

    claims_token = f"c:0t.c|tenant|{GROUP_ID}"
    assert expand_entra_group(reader, claims_token, expansions) == expected
    assert reader.operations() == ["list_entra_group_members"]


def test_a_failed_member_read_is_not_kept() -> None:
    reader = FakeSharepointReader(entra_members={GROUP_ID: RuntimeError("Graph")})
    expansions = EntraGroupExpansions()

    with pytest.raises(RuntimeError):
        expand_entra_group(reader, GROUP_ID, expansions)
    reader.entra_members[GROUP_ID] = [_user("ada@contoso.com")]

    assert expand_entra_group(reader, GROUP_ID, expansions) == (
        set(),
        {"ada@contoso.com"},
    )


def test_a_failed_name_lookup_is_not_kept() -> None:
    reader = FakeSharepointReader(
        entra_group_ids={"Engineering": None},
        entra_members={GROUP_ID: [_user("ada@contoso.com")]},
    )
    expansions = EntraGroupExpansions()

    assert expand_entra_group(reader, "Engineering", expansions) == (set(), set())
    reader.entra_group_ids["Engineering"] = GROUP_ID

    assert expand_entra_group(reader, "Engineering", expansions) == (
        set(),
        {"ada@contoso.com"},
    )


def test_a_group_past_the_memory_limit_is_read_again() -> None:
    other_group_id = "33333333-3333-3333-3333-333333333333"
    reader = FakeSharepointReader(
        entra_members={
            GROUP_ID: [_user("ada@contoso.com"), _user("bob@contoso.com")],
            other_group_id: [_user("cy@contoso.com")],
        }
    )
    expansions = EntraGroupExpansions()

    with patch(f"{MODULE}.MAX_KEPT_ENTRA_MEMBERS", 2):
        for _ in range(2):
            assert expand_entra_group(reader, GROUP_ID, expansions) == (
                set(),
                {"ada@contoso.com", "bob@contoso.com"},
            )
            assert expand_entra_group(reader, other_group_id, expansions) == (
                set(),
                {"cy@contoso.com"},
            )

    assert [call.key for call in reader.calls] == [
        GROUP_ID,
        other_group_id,
        other_group_id,
    ]
