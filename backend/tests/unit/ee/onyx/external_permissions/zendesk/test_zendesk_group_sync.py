from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock

import pytest

from ee.onyx.external_permissions.zendesk.group_sync import (
    in_segment,
    is_guide_manager,
    ticket_access_of,
    zendesk_groups,
)
from onyx.connectors.zendesk.connector import ZendeskConnector
from onyx.connectors.zendesk.models import (
    ZendeskCustomRole,
    ZendeskMembership,
    ZendeskOrganization,
    ZendeskTicketAccess,
    ZendeskUser,
    ZendeskUserSegment,
)

ROLES = {
    1: ZendeskCustomRole(id=1, ticket_access="all", forum_access="full"),
    2: ZendeskCustomRole(id=2, ticket_access="within-groups", forum_access="readonly"),
    3: ZendeskCustomRole(id=3, ticket_access="within-groups-and-public-groups"),
    4: ZendeskCustomRole(id=4, ticket_access="within-organization"),
    5: ZendeskCustomRole(id=5, ticket_access="something-new"),
}
ADMIN = ZendeskUser(id=10, email="admin@acme.com", role="admin")
LEAD = ZendeskUser(id=11, email="lead@acme.com", role="agent", custom_role_id=1)
GROUP_AGENT = ZendeskUser(
    id=12,
    email="group@acme.com",
    role="agent",
    custom_role_id=2,
    ticket_restriction="groups",
)
PUBLIC_AGENT = ZendeskUser(
    id=13, email="public@acme.com", role="agent", custom_role_id=3
)
ORG_AGENT = ZendeskUser(id=14, email="org@acme.com", role="agent", custom_role_id=4)
ODD_AGENT = ZendeskUser(
    id=15,
    email="odd@acme.com",
    role="agent",
    custom_role_id=5,
    ticket_restriction="assigned",
)
VIP = ZendeskUser(id=20, email="vip@example.com", role="end-user", tags=["vip"])
PLAIN = ZendeskUser(id=21, email="plain@example.com", role="end-user")
SUSPENDED = ZendeskUser(
    id=22, email="gone@example.com", role="end-user", suspended=True
)
USERS = [
    ADMIN,
    LEAD,
    GROUP_AGENT,
    PUBLIC_AGENT,
    ORG_AGENT,
    ODD_AGENT,
    VIP,
    PLAIN,
    SUSPENDED,
]
SHARED_ORG = ZendeskOrganization(id=30, shared_tickets=True, tags=["partner"])
PRIVATE_ORG = ZendeskOrganization(id=31, shared_tickets=False)
GROUP = 40
ORG_MEMBERSHIPS = [
    ZendeskMembership(user_id=VIP.id, container_id=SHARED_ORG.id),
    ZendeskMembership(user_id=PLAIN.id, container_id=PRIVATE_ORG.id),
    ZendeskMembership(user_id=ORG_AGENT.id, container_id=SHARED_ORG.id),
    ZendeskMembership(user_id=SUSPENDED.id, container_id=SHARED_ORG.id),
]
BRAND = 60
OTHER_BRAND = 61
BRAND_MEMBERSHIPS = [
    *(
        ZendeskMembership(user_id=user.id, container_id=BRAND)
        for user in (ADMIN, LEAD, GROUP_AGENT, PUBLIC_AGENT, ORG_AGENT, ODD_AGENT)
    ),
    *(
        ZendeskMembership(user_id=user.id, container_id=OTHER_BRAND)
        for user in (ADMIN, PUBLIC_AGENT)
    ),
]
GROUP_MEMBERSHIPS = [
    ZendeskMembership(user_id=user.id, container_id=GROUP)
    for user in (ADMIN, LEAD, GROUP_AGENT, PUBLIC_AGENT, ORG_AGENT)
]
SEGMENTS = [
    ZendeskUserSegment(
        id=50, user_type="signed_in_users", tags=["vip"], organization_ids=[30]
    ),
    ZendeskUserSegment(id=51, user_type="signed_in_users", or_tags=["partner", "x"]),
    ZendeskUserSegment(id=52, user_type="staff", group_ids=[GROUP]),
    ZendeskUserSegment(
        id=53, user_type="signed_in_users", tags=["nobody"], added_user_ids=[PLAIN.id]
    ),
]


def test_ticket_access_of() -> None:
    assert ticket_access_of(LEAD, ROLES) == ZendeskTicketAccess.ALL
    assert ticket_access_of(PUBLIC_AGENT, ROLES) == (
        ZendeskTicketAccess.GROUPS_AND_PUBLIC_GROUPS
    )
    assert ticket_access_of(ODD_AGENT, ROLES) is None
    assert ticket_access_of(GROUP_AGENT, None) == ZendeskTicketAccess.GROUPS
    # A listed plan without the agent's role grants nothing, whatever the
    # restriction says.
    assert (
        ticket_access_of(LEAD.model_copy(update={"ticket_restriction": None}), {})
        is None
    )
    # Admins have their own group; end users have no agent access.
    assert ticket_access_of(ADMIN, ROLES) is None
    assert ticket_access_of(VIP, ROLES) is None
    # Agents without a custom role go by ticket_restriction.
    assert ticket_access_of(ZendeskUser(id=1, role="agent"), {}) == (
        ZendeskTicketAccess.ALL
    )
    assert ticket_access_of(
        ZendeskUser(id=1, role="agent", ticket_restriction="groups"), {}
    ) == (ZendeskTicketAccess.GROUPS)
    assert (
        ticket_access_of(
            ZendeskUser(id=1, role="agent", ticket_restriction="requested"), {}
        )
        is None
    )


def test_is_guide_manager() -> None:
    assert is_guide_manager(ADMIN, ROLES)
    assert is_guide_manager(LEAD, ROLES)
    assert not is_guide_manager(GROUP_AGENT, ROLES)
    assert not is_guide_manager(VIP, ROLES)


@pytest.mark.parametrize(
    "user, organizations, organization_tags, groups, members",
    [
        (VIP, {30}, {"partner"}, set(), {50, 51}),
        (VIP, set(), set(), set(), set()),
        # Organization tags count for end users; added users skip the filters.
        (PLAIN, {31}, set(), set(), {53}),
        # Organization filters apply to end users only.
        (LEAD.model_copy(update={"tags": ["vip"]}), set(), set(), {GROUP}, {50, 52}),
        # Staff segments need staff in one of the groups.
        (GROUP_AGENT, set(), set(), {GROUP}, {52}),
        (GROUP_AGENT, set(), set(), set(), set()),
    ],
)
def test_in_segment(
    user: ZendeskUser,
    organizations: set[int],
    organization_tags: set[str],
    groups: set[int],
    members: set[int],
) -> None:
    assert {
        segment.id
        for segment in SEGMENTS
        if in_segment(user, segment, organizations, organization_tags, groups)
    } == members


def _connector(
    content_type: str,
    grant_end_users: bool = False,
    permission_email_domains: list[str] | None = None,
) -> ZendeskConnector:
    connector = ZendeskConnector(
        content_type=content_type,
        grant_end_users=grant_end_users,
        permission_email_domains=permission_email_domains,
    )
    connector.subdomain = "acme"
    ops = MagicMock()

    def users(staff_only: bool = False) -> Iterator[list[ZendeskUser]]:
        yield [user for user in USERS if not staff_only or user.is_staff]

    ops.iterate_users.side_effect = users
    ops.list_custom_roles.return_value = list(ROLES.values())

    def organization_memberships(
        user_id: int | None = None,
    ) -> Iterator[list[ZendeskMembership]]:
        yield [m for m in ORG_MEMBERSHIPS if user_id is None or m.user_id == user_id]

    def organization_users(organization_id: int) -> Iterator[list[ZendeskUser]]:
        member_ids = {
            m.user_id for m in ORG_MEMBERSHIPS if m.container_id == organization_id
        }
        yield [user for user in USERS if user.id in member_ids]

    ops.iterate_organization_memberships.side_effect = organization_memberships
    ops.iterate_organization_users.side_effect = organization_users
    ops.iterate_group_memberships.side_effect = lambda: iter([GROUP_MEMBERSHIPS])
    ops.iterate_organizations.side_effect = lambda: iter([[SHARED_ORG, PRIVATE_ORG]])
    ops.list_user_segments.return_value = SEGMENTS
    ops.list_brand_ids.return_value = [BRAND, OTHER_BRAND]
    ops.iterate_brand_memberships.side_effect = lambda: iter([BRAND_MEMBERSHIPS])
    connector._ops = ops
    return connector


def _groups(connector: ZendeskConnector) -> dict[str, list[str]]:
    return {group.id: group.user_emails for group in zendesk_groups(connector)}


def test_article_groups() -> None:
    groups = _groups(_connector("articles"))
    assert groups["acme:all_users"] == sorted(
        user.email for user in USERS if user is not SUSPENDED and user.email
    )
    assert groups["acme:guide_managers"] == ["admin@acme.com", "lead@acme.com"]
    assert groups["acme:segment:50"] == ["vip@example.com"]
    assert groups["acme:segment:51"] == ["vip@example.com"]
    assert groups["acme:segment:52"] == sorted(
        [
            "admin@acme.com",
            "lead@acme.com",
            "group@acme.com",
            "public@acme.com",
            "org@acme.com",
        ]
    )
    assert groups["acme:segment:53"] == ["plain@example.com"]


def test_ticket_groups_without_end_users() -> None:
    connector = _connector("tickets")
    groups = _groups(connector)
    assert groups == {
        "acme:admins": ["admin@acme.com"],
        "acme:brand:60:all_tickets": ["lead@acme.com"],
        "acme:brand:60:public_groups": ["public@acme.com"],
        "acme:brand:60:group:40": ["group@acme.com", "public@acme.com"],
        "acme:brand:60:org_agents:30": ["org@acme.com"],
        # Only the public-groups agent is in the other brand.
        "acme:brand:61:public_groups": ["public@acme.com"],
        "acme:brand:61:group:40": ["public@acme.com"],
    }
    # Without end-user grants, only staff are read, and only the memberships of
    # agents limited to organizations.
    ops: Any = connector.ops
    assert ops.iterate_users.call_args.kwargs == {"staff_only": True}
    ops.iterate_organizations.assert_not_called()
    assert [c.kwargs for c in ops.iterate_organization_memberships.call_args_list] == [
        {"user_id": ORG_AGENT.id}
    ]


def test_one_brand_without_memberships_groups_every_agent() -> None:
    connector = _connector("tickets")
    ops: Any = connector.ops
    ops.list_brand_ids.return_value = [BRAND]
    ops.iterate_brand_memberships.side_effect = lambda: iter([])
    groups = _groups(connector)
    assert groups["acme:brand:60:all_tickets"] == ["lead@acme.com"]
    assert groups["acme:brand:60:group:40"] == ["group@acme.com", "public@acme.com"]


def test_article_groups_do_not_read_brands() -> None:
    connector = _connector("articles")
    _groups(connector)
    ops: Any = connector.ops
    ops.list_brand_ids.assert_not_called()
    ops.iterate_brand_memberships.assert_not_called()


def test_ticket_groups_with_end_users() -> None:
    groups = _groups(_connector("tickets", grant_end_users=True))
    # Only organizations that share tickets, and no suspended users.
    assert groups["acme:org_end_users:30"] == ["vip@example.com"]
    assert "acme:org_end_users:31" not in groups


def test_a_listing_past_the_limit_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    import ee.onyx.external_permissions.zendesk.group_sync as group_sync

    monkeypatch.setattr(group_sync, "MAX_LISTED_ITEMS", 3)
    with pytest.raises(RuntimeError, match="most it holds in memory"):
        _groups(_connector("articles"))


def test_an_individual_only_segment_holds_only_its_users() -> None:
    segment = ZendeskUserSegment(
        id=54, user_type="signed_in_users", added_user_ids=[PLAIN.id]
    )
    assert in_segment(PLAIN, segment, set(), set(), set())
    assert not in_segment(VIP, segment, {30}, {"partner"}, set())
    assert not in_segment(LEAD, segment, set(), set(), {GROUP})


def test_the_membership_limit_counts_memberships(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One user in many organizations still counts each membership."""
    import ee.onyx.external_permissions.zendesk.group_sync as group_sync

    monkeypatch.setattr(group_sync, "MAX_LISTED_ITEMS", 2)
    pages = [[ZendeskMembership(user_id=1, container_id=org) for org in (1, 2, 3)]]
    with pytest.raises(RuntimeError, match="most it holds in memory"):
        group_sync._memberships(pages, group_sync._Deadline(), "memberships")


def test_zendesk_indexing_reads_access_on_every_run() -> None:
    """A ticket that gains an internal note after the first index must lose
    its end users when the note is indexed, not at the next doc sync."""
    from ee.onyx.external_permissions.sync_params import (
        source_fetches_permissions_on_every_index,
    )
    from onyx.configs.constants import DocumentSource

    assert source_fetches_permissions_on_every_index(DocumentSource.ZENDESK)
    assert not source_fetches_permissions_on_every_index(DocumentSource.YOUTRACK)


def test_email_domains_keep_users_outside_them_out_of_every_group() -> None:
    groups = _groups(_connector("articles", permission_email_domains=[" @ACME.com "]))
    assert groups["acme:all_users"] == sorted(
        user.email for user in USERS if user.email and user.email.endswith("@acme.com")
    )
    # The end users in example.com match these segments without the domains.
    assert groups["acme:segment:50"] == []
    assert groups["acme:segment:51"] == []
    assert groups["acme:segment:53"] == []
    assert groups["acme:segment:52"] == sorted(
        [
            "admin@acme.com",
            "lead@acme.com",
            "group@acme.com",
            "public@acme.com",
            "org@acme.com",
        ]
    )


def test_the_limit_counts_only_users_in_the_email_domains(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An account with more users than the limit, most of them outside the
    domains (for example customers), still syncs."""
    import ee.onyx.external_permissions.zendesk.group_sync as group_sync

    acme_users = [
        user for user in USERS if user.email and user.email.endswith("@acme.com")
    ]
    monkeypatch.setattr(group_sync, "MAX_LISTED_ITEMS", len(acme_users))
    with pytest.raises(RuntimeError, match="most it holds in memory"):
        _groups(_connector("articles"))
    groups = _groups(_connector("articles", permission_email_domains=["acme.com"]))
    assert len(groups["acme:all_users"]) == len(acme_users)


def test_email_domains_limit_the_end_users_of_shared_organizations() -> None:
    groups = _groups(
        _connector(
            "tickets", grant_end_users=True, permission_email_domains=["acme.com"]
        )
    )
    assert groups["acme:org_end_users:30"] == []
    assert groups["acme:admins"] == ["admin@acme.com"]


def test_email_domains_limit_the_emails_a_ticket_grants(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import onyx.connectors.zendesk.connector as connector_module
    from onyx.access.models import ExternalAccess

    access = ExternalAccess(
        external_user_emails={"lead@acme.com", "vip@example.com"},
        external_user_group_ids={"acme:admins"},
        is_public=False,
    )
    monkeypatch.setattr(connector_module, "access_enabled", lambda: True)
    monkeypatch.setattr(connector_module, "get_ticket_access", lambda *_: access)
    for domains, emails in (
        (None, {"lead@acme.com", "vip@example.com"}),
        (["acme.com"], {"lead@acme.com"}),
    ):
        connector = _connector("tickets", permission_email_domains=domains)
        result = connector._ticket_access({"id": 1}, ({}, {}, {}), comments=[])
        assert result is not None
        assert result.external_user_emails == emails
        assert result.external_user_group_ids == {"acme:admins"}
