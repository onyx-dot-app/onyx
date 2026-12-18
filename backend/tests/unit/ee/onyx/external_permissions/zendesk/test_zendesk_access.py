from typing import Any
from unittest.mock import MagicMock

import pytest

from ee.onyx.external_permissions.zendesk.access import (
    article_access,
    ticket_access,
)
from onyx.access.models import ExternalAccess
from onyx.connectors.exceptions import InsufficientPermissionsError
from onyx.connectors.models import Document, SlimDocument
from onyx.connectors.zendesk.access import (
    grants_end_users,
    has_internal_note,
    read_brand_members,
)
from onyx.connectors.zendesk.connector import ZendeskConnector
from onyx.connectors.zendesk.models import (
    ZendeskBrandMembers,
    ZendeskGroup,
    ZendeskMembership,
    ZendeskOrganization,
    ZendeskUser,
)
from onyx.connectors.zendesk.source_operations import ZendeskSourceOperations
from tests.unit.onyx.connectors.utils import load_everything_from_checkpoint_connector
from tests.unit.onyx.connectors.zendesk.utils import set_request_function

SUBDOMAIN = "Acme"
ADMIN = ZendeskUser(id=1, email="Admin@acme.com", role="admin")
AGENT = ZendeskUser(id=2, email="agent@acme.com", role="agent")
REQUESTER = ZendeskUser(id=3, email="customer@example.com", role="end-user")
CC = ZendeskUser(id=4, email="cc@example.com", role="end-user")
SUSPENDED = ZendeskUser(id=5, email="gone@example.com", role="agent", suspended=True)
USERS = {user.id: user for user in (ADMIN, AGENT, REQUESTER, CC, SUSPENDED)}
PRIVATE_GROUP = ZendeskGroup(id=10, is_public=False)
PUBLIC_GROUP = ZendeskGroup(id=11, is_public=True)
GROUPS = {group.id: group for group in (PRIVATE_GROUP, PUBLIC_GROUP)}
SHARED_ORG = ZendeskOrganization(id=20, shared_tickets=True)
ORGS = {SHARED_ORG.id: SHARED_ORG}
BRAND = 1
OTHER_BRAND = 2
BRANDS = ZendeskBrandMembers(
    by_brand={BRAND: {ADMIN.id, AGENT.id}, OTHER_BRAND: {ADMIN.id}}
)


def _ticket(**fields: Any) -> dict[str, Any]:
    return {
        "id": 100,
        "brand_id": BRAND,
        "requester_id": REQUESTER.id,
        "assignee_id": AGENT.id,
        "group_id": PRIVATE_GROUP.id,
        "organization_id": SHARED_ORG.id,
        "email_cc_ids": [CC.id],
        "follower_ids": [SUSPENDED.id],
        "collaborator_ids": [CC.id, SUSPENDED.id],
        **fields,
    }


def test_article_without_segments_is_for_signed_in_users() -> None:
    access = article_access(SUBDOMAIN, {"id": 1, "user_segment_ids": []}, False)
    assert access == ExternalAccess(
        external_user_emails=set(),
        external_user_group_ids={"acme:all_users"},
        is_public=False,
    )


def test_article_without_segments_on_an_open_help_center_is_public() -> None:
    assert article_access(SUBDOMAIN, {"id": 1}, True).is_public


def test_article_with_segments_names_them_and_guide_managers() -> None:
    access = article_access(SUBDOMAIN, {"id": 1, "user_segment_ids": [7, 8]}, True)
    assert not access.is_public
    assert access.external_user_group_ids == {
        "acme:guide_managers",
        "acme:segment:7",
        "acme:segment:8",
    }


def test_ticket_with_internal_note_grants_agents_only() -> None:
    access = ticket_access(SUBDOMAIN, _ticket(), USERS, GROUPS, ORGS, BRANDS, True)
    assert access.external_user_group_ids == {
        "acme:admins",
        "acme:brand:1:all_tickets",
        "acme:brand:1:group:10",
        "acme:brand:1:org_agents:20",
    }
    assert access.external_user_emails == {"agent@acme.com"}
    assert not access.is_public


def test_ticket_without_internal_note_grants_end_users() -> None:
    access = ticket_access(
        SUBDOMAIN, _ticket(group_id=PUBLIC_GROUP.id), USERS, GROUPS, ORGS, BRANDS, False
    )
    assert access.external_user_group_ids == {
        "acme:admins",
        "acme:brand:1:all_tickets",
        "acme:brand:1:group:11",
        "acme:brand:1:public_groups",
        "acme:brand:1:org_agents:20",
        "acme:org_end_users:20",
    }
    assert access.external_user_emails == {
        "agent@acme.com",
        "customer@example.com",
        "cc@example.com",
    }


def test_unknown_users_groups_and_orgs_grant_nothing() -> None:
    access = ticket_access(SUBDOMAIN, _ticket(), {}, {}, {}, BRANDS, False)
    assert access.external_user_emails == set()
    assert "acme:brand:1:public_groups" not in access.external_user_group_ids
    assert "acme:org_end_users:20" not in access.external_user_group_ids


def test_grants_end_users() -> None:
    assert grants_end_users(_ticket(), USERS, ORGS)
    agents_only = _ticket(
        requester_id=AGENT.id,
        email_cc_ids=[],
        collaborator_ids=[],
        organization_id=None,
    )
    assert not grants_end_users(agents_only, USERS, ORGS)
    assert grants_end_users(
        {**agents_only, "organization_id": SHARED_ORG.id}, USERS, ORGS
    )


def test_has_internal_note() -> None:
    assert not has_internal_note([{"public": True}])
    assert has_internal_note([{"public": True}, {"public": False}])
    assert has_internal_note([{}])


def _ticket_page(ticket: dict[str, Any]) -> dict[str, Any]:
    return {
        "tickets": [ticket],
        "end_of_stream": True,
        "end_time": 1,
        "users": [user.model_dump() for user in USERS.values()],
        "groups": [group.model_dump() for group in GROUPS.values()],
        "organizations": [org.model_dump() for org in ORGS.values()],
    }


BRAND_RESPONSES: dict[str, Any] = {
    "brands": {"brands": [{"id": BRAND}, {"id": OTHER_BRAND}]},
    "brand_agents": {
        "brand_agents": [
            {"user_id": user_id, "brand_id": brand_id}
            for brand_id, user_ids in BRANDS.by_brand.items()
            for user_id in user_ids or ()
        ]
    },
}


def _ticket_requests(page: dict[str, Any]) -> MagicMock:
    responses = {**BRAND_RESPONSES, "incremental/tickets.json": page}
    return MagicMock(side_effect=lambda endpoint, _params: responses[endpoint])


def test_perm_sync_slim_reads_comments_only_when_end_users_would_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agents_only = _ticket(
        id=101,
        requester_id=AGENT.id,
        email_cc_ids=[],
        collaborator_ids=[],
        organization_id=None,
    )
    responses: dict[str, Any] = {
        **BRAND_RESPONSES,
        "incremental/tickets.json": {
            **_ticket_page(_ticket()),
            "tickets": [_ticket(), agents_only],
        },
        "tickets/100/comments": {"comments": [{"public": True}]},
    }
    make_request = MagicMock(side_effect=lambda endpoint, _params: responses[endpoint])
    connector = ZendeskConnector(content_type="tickets", grant_end_users=True)
    set_request_function(monkeypatch, connector, make_request)

    docs = [
        doc for batch in connector.retrieve_all_slim_docs_perm_sync() for doc in batch
    ]

    endpoints = [c.args[0] for c in make_request.call_args_list]
    assert endpoints.count("tickets/100/comments") == 1
    assert "tickets/101/comments" not in endpoints
    access = {
        doc.id: doc.external_access for doc in docs if isinstance(doc, SlimDocument)
    }
    assert access["zendesk_ticket_100"] is not None
    assert "customer@example.com" in access["zendesk_ticket_100"].external_user_emails
    assert access["zendesk_ticket_101"] is not None
    assert access["zendesk_ticket_101"].external_user_emails == {"agent@acme.com"}


def test_pruning_slim_reads_no_access(monkeypatch: pytest.MonkeyPatch) -> None:
    make_request = MagicMock(
        return_value={"tickets": [_ticket()], "end_of_stream": True, "end_time": 1}
    )
    connector = ZendeskConnector(content_type="tickets", grant_end_users=True)
    set_request_function(monkeypatch, connector, make_request)

    docs = [doc for batch in connector.retrieve_all_slim_docs() for doc in batch]

    assert [c.args[0] for c in make_request.call_args_list] == [
        "incremental/tickets.json"
    ]
    assert "include" not in make_request.call_args_list[0].args[1]
    assert all(
        isinstance(doc, SlimDocument) and doc.external_access is None for doc in docs
    )


def test_perm_sync_indexing_uses_the_comments_it_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses: dict[str, Any] = {
        **BRAND_RESPONSES,
        "guide/content_tags": {"records": []},
        "incremental/tickets.json": _ticket_page(_ticket()),
        "tickets/100/comments": {
            "comments": [
                {"public": True, "body": "question", "author_id": AGENT.id},
                {"public": False, "body": "internal", "author_id": AGENT.id},
            ]
        },
        f"users/{AGENT.id}": {"user": AGENT.model_dump()},
    }
    make_request = MagicMock(side_effect=lambda endpoint, _params: responses[endpoint])
    connector = ZendeskConnector(content_type="tickets", grant_end_users=True)
    set_request_function(monkeypatch, connector, make_request)
    # The helper drives load_from_checkpoint; point it at the perm-sync path.
    monkeypatch.setattr(
        connector, "load_from_checkpoint", connector.load_from_checkpoint_with_perm_sync
    )

    outputs = load_everything_from_checkpoint_connector(connector, 0, 2_000_000_000)

    docs = [
        item
        for output in outputs
        for item in output.items
        if isinstance(item, Document)
    ]
    assert len(docs) == 1
    assert docs[0].external_access is not None
    assert docs[0].external_access.external_user_emails == {"agent@acme.com"}
    endpoints = [c.args[0] for c in make_request.call_args_list]
    assert endpoints.count("tickets/100/comments") == 1


def test_unknown_role_counts_as_end_user() -> None:
    unknown = ZendeskUser(id=6, email="who@example.com", role=None)
    ticket = _ticket(requester_id=unknown.id, email_cc_ids=[], collaborator_ids=[])
    users = {**USERS, unknown.id: unknown}
    assert grants_end_users(ticket, users, {})
    access = ticket_access(SUBDOMAIN, ticket, users, GROUPS, {}, BRANDS, True)
    assert "who@example.com" not in access.external_user_emails


def test_slim_walks_skip_what_indexing_skips(monkeypatch: pytest.MonkeyPatch) -> None:
    deleted = _ticket(id=102, status="deleted")
    page = {**_ticket_page(_ticket()), "tickets": [deleted]}
    brands = {"brands": [{"id": 1}], "meta": {"has_more": False}}
    memberships = {"brand_agents": [], "meta": {"has_more": False}}
    make_request = MagicMock(
        side_effect=lambda endpoint, _params: {
            "brands": brands,
            "brand_agents": memberships,
        }.get(endpoint, page)
    )
    connector = ZendeskConnector(content_type="tickets", grant_end_users=True)
    set_request_function(monkeypatch, connector, make_request)

    for walk in (
        connector.retrieve_all_slim_docs,
        connector.retrieve_all_slim_docs_perm_sync,
    ):
        assert [doc for batch in walk() for doc in batch] == []
    # The deleted ticket's comments are never read.
    assert not any("comments" in c.args[0] for c in make_request.call_args_list)


def test_skipped_articles_are_not_listed_or_probed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    articles = [
        {"id": 1, "body": "<p>x</p>", "draft": True},
        {"id": 2, "body": None},
        {"id": 3, "body": "<p>x</p>", "user_segment_ids": []},
    ]
    make_request = MagicMock(
        return_value={"articles": articles, "meta": {"has_more": False}}
    )
    connector = ZendeskConnector(content_type="articles")
    set_request_function(monkeypatch, connector, make_request)
    probe = MagicMock(return_value=False)
    monkeypatch.setattr(connector.ops, "is_article_public", probe)

    docs = [
        doc for batch in connector.retrieve_all_slim_docs_perm_sync() for doc in batch
    ]

    assert [doc.id for doc in docs if isinstance(doc, SlimDocument)] == ["article:3"]
    assert len(docs) == 1
    probe.assert_called_once_with(article_id=3, locale=None)


def test_missing_comments_count_as_internal_note(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from onyx.connectors.zendesk.source_operations import ZendeskRequestError

    def make_request(endpoint: str, _params: dict[str, Any]) -> dict[str, Any]:
        if endpoint == "tickets/100/comments":
            raise ZendeskRequestError(404, "gone")
        if endpoint in BRAND_RESPONSES:
            return BRAND_RESPONSES[endpoint]
        return _ticket_page(_ticket())

    connector = ZendeskConnector(content_type="tickets", grant_end_users=True)
    set_request_function(monkeypatch, connector, make_request)

    docs = [
        doc for batch in connector.retrieve_all_slim_docs_perm_sync() for doc in batch
    ]

    assert isinstance(docs[0], SlimDocument)
    assert docs[0].external_access is not None
    assert docs[0].external_access.external_user_emails == {"agent@acme.com"}


def test_end_users_are_not_granted_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    make_request = _ticket_requests(_ticket_page(_ticket()))
    connector = ZendeskConnector(content_type="tickets")
    set_request_function(monkeypatch, connector, make_request)

    docs = [
        doc for batch in connector.retrieve_all_slim_docs_perm_sync() for doc in batch
    ]

    # No comment read, and only agents are granted.
    assert {c.args[0] for c in make_request.call_args_list} == {
        "incremental/tickets.json",
        "brands",
        "brand_agents",
    }
    assert isinstance(docs[0], SlimDocument)
    assert docs[0].external_access is not None
    assert docs[0].external_access.external_user_emails == {"agent@acme.com"}
    assert (
        "acme:org_end_users:20" not in docs[0].external_access.external_user_group_ids
    )


def test_ticket_without_group_is_for_public_group_agents() -> None:
    access = ticket_access(
        SUBDOMAIN, _ticket(group_id=None), USERS, GROUPS, ORGS, BRANDS, True
    )
    assert "acme:brand:1:public_groups" in access.external_user_group_ids


def test_a_stop_before_the_last_batch_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """A listing smaller than one batch must not end normally after a stop."""
    make_request = MagicMock(
        return_value={
            "articles": [{"id": 1, "body": "<p>x</p>", "user_segment_ids": [3]}],
            "meta": {"has_more": False},
        }
    )
    connector = ZendeskConnector(content_type="articles")
    set_request_function(monkeypatch, connector, make_request)
    callback = MagicMock()
    callback.should_stop.side_effect = [False, True]

    with pytest.raises(RuntimeError):
        list(connector.retrieve_all_slim_docs(callback=callback))


def test_agents_outside_the_brand_read_only_as_watchers() -> None:
    """Zendesk answers 403 to an assignee or a requester outside the ticket's
    brand, and lets a CC or a follower read it."""
    for field in ("assignee_id", "requester_id"):
        ticket = _ticket(
            **{"assignee_id": None, "requester_id": None, field: AGENT.id},
            brand_id=OTHER_BRAND,
        )
        access = ticket_access(SUBDOMAIN, ticket, USERS, GROUPS, ORGS, BRANDS, True)
        assert access.external_user_emails == set()
        # Every agent group is the other brand's.
        assert access.external_user_group_ids == {
            "acme:admins",
            "acme:brand:2:all_tickets",
            "acme:brand:2:group:10",
            "acme:brand:2:org_agents:20",
        }
    for field in ("email_cc_ids", "follower_ids", "collaborator_ids"):
        ticket = _ticket(brand_id=OTHER_BRAND, **{field: [AGENT.id]})
        access = ticket_access(SUBDOMAIN, ticket, USERS, GROUPS, ORGS, BRANDS, True)
        assert access.external_user_emails == {"agent@acme.com"}


def test_brands_do_not_limit_admins_and_end_users() -> None:
    ticket = _ticket(brand_id=OTHER_BRAND, assignee_id=ADMIN.id)
    access = ticket_access(SUBDOMAIN, ticket, USERS, GROUPS, ORGS, BRANDS, False)
    assert access.external_user_emails == {
        "admin@acme.com",
        "customer@example.com",
        "cc@example.com",
    }
    assert "acme:org_end_users:20" in access.external_user_group_ids


@pytest.mark.parametrize("brand_id", [None, 99])
def test_a_ticket_of_a_deleted_brand_is_for_admins(brand_id: int | None) -> None:
    ticket = _ticket(brand_id=brand_id)
    access = ticket_access(SUBDOMAIN, ticket, USERS, GROUPS, ORGS, BRANDS, True)
    assert access.external_user_emails == set()
    assert "acme:admins" in access.external_user_group_ids
    assert "acme:brand:1:all_tickets" not in access.external_user_group_ids


def _brand_ops(brand_ids: list[int], pages: list[list[ZendeskMembership]]) -> MagicMock:
    ops = MagicMock(spec=ZendeskSourceOperations)
    ops.list_brand_ids.return_value = brand_ids
    ops.iterate_brand_memberships.return_value = iter(pages)
    return ops


def test_read_brand_members() -> None:
    on_page = MagicMock()
    members = read_brand_members(
        _brand_ops(
            [1, 2],
            [
                [ZendeskMembership(user_id=10, container_id=1)],
                [ZendeskMembership(user_id=11, container_id=1)],
            ],
        ),
        on_page,
    )
    assert members.by_brand == {1: {10, 11}, 2: set()}
    assert not members.includes(2, 10)
    assert on_page.call_count == 2


def test_one_brand_without_memberships_has_every_agent() -> None:
    members = read_brand_members(_brand_ops([1], []))
    assert members.includes(1, 10)
    assert not members.includes(2, 10)
    assert not members.includes(None, 10)


def test_several_brands_without_memberships_fail() -> None:
    with pytest.raises(InsufficientPermissionsError, match="more than one brand"):
        read_brand_members(_brand_ops([1, 2], []))


def test_unreadable_brand_memberships_fail_the_run_not_each_ticket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses: dict[str, Any] = {
        **BRAND_RESPONSES,
        "brand_agents": {"brand_agents": []},
        "incremental/tickets.json": _ticket_page(_ticket()),
    }
    connector = ZendeskConnector(content_type="tickets")
    set_request_function(
        monkeypatch, connector, lambda endpoint, _params: responses[endpoint]
    )
    checkpoint = connector.build_dummy_checkpoint()
    checkpoint.cached_content_tags = {}
    with pytest.raises(InsufficientPermissionsError):
        list(
            connector.load_from_checkpoint_with_perm_sync(0, 2_000_000_000, checkpoint)
        )
