"""Dispatcher-level tests for Confluence space permission sync.

The companion file `backend/tests/unit/onyx/connectors/confluence/test_onyx_confluence.py`
covers the Confluence transport client (REST 404/500 handling, version
probe, userKey-email cache). Tests here cover the EE-side dispatcher in
`ee/onyx/external_permissions/confluence/space_access.py` -- which path
gets picked, how the REST response shape is translated into ExternalAccess,
and how the anonymous endpoint plays into is_public.
"""

from collections.abc import Generator
from typing import Any
from unittest import mock

import pytest

from ee.onyx.external_permissions.confluence import space_access
from ee.onyx.external_permissions.confluence.constants import ALL_CONF_EMAILS_GROUP_NAME
from onyx.connectors.confluence import source_operations
from onyx.connectors.confluence.connector import ConfluenceConnector
from onyx.connectors.confluence.source_operations import (
    ConfluenceRestSpacePermissionsNotAvailableError,
    ConfluenceSourceOperations,
)
from onyx.connectors.models import SlimDocument
from tests.unit.onyx.connectors.confluence.confluence_gateway_fakes import (
    gateway_with_client,
)


def _read_permission_for_group(group_name: str, space_key: str = "ENG") -> dict:
    return {
        "operation": {"targetType": "space", "operationKey": "read"},
        "subject": {"type": "group", "name": group_name},
        "spaceKey": space_key,
        "spaceId": 131083,
    }


def _read_permission_for_user(user_key: str, space_key: str = "ENG") -> dict:
    return {
        "operation": {"targetType": "space", "operationKey": "read"},
        "subject": {"type": "user", "userKey": user_key},
        "spaceKey": space_key,
        "spaceId": 131083,
    }


def _anonymous_read_permission() -> dict:
    return {"operation": {"targetType": "space", "operationKey": "read"}}


def _make_client(
    *,
    supports_rest: bool,
    rest_permissions: list[dict[str, Any]] | Exception | None = None,
    anonymous_permissions: list[dict[str, Any]] | None = None,
    jsonrpc_permissions: list[dict[str, Any]] | None = None,
) -> mock.Mock:
    client = mock.Mock()
    client._url = "https://confluence.example.com"
    client.get_server_version.return_value = (9, 1) if supports_rest else (8, 9)

    if isinstance(rest_permissions, Exception):
        client.get_all_space_permissions_server_rest.side_effect = rest_permissions
    else:
        client.get_all_space_permissions_server_rest.return_value = (
            rest_permissions or []
        )

    client.get_anonymous_space_permissions_server_rest.return_value = (
        anonymous_permissions or []
    )
    client.get_all_space_permissions_server.return_value = jsonrpc_permissions or []
    return client


def _gateway(client: mock.Mock) -> ConfluenceSourceOperations:
    return gateway_with_client(client, wiki_base=client._url)


@pytest.fixture
def patched_userkey_resolver() -> Generator[dict[str, str | None], None, None]:
    """Make the userKey email lookup return whatever the test sets in the
    returned dict, with no real network involvement.
    """
    fake_db: dict[str, str | None] = {}

    def fake_resolver(_client: object, user_key: str) -> str | None:
        return fake_db.get(user_key)

    with mock.patch.object(
        source_operations,
        "_get_user_email_by_userkey",
        side_effect=fake_resolver,
    ):
        yield fake_db


def test_dispatcher_uses_rest_for_dc_91_plus(
    patched_userkey_resolver: dict[str, str | None],
) -> None:
    """DC 9.1+ should use the REST API, never touching the legacy JSON-RPC
    method. This is the actual production fix for cc_pair=44 / cc_pair=50.
    """
    patched_userkey_resolver["userkey-alice"] = "alice@example.com"
    client = _make_client(
        supports_rest=True,
        rest_permissions=[
            _read_permission_for_group("confluence-users"),
            _read_permission_for_user("userkey-alice"),
        ],
    )

    access = space_access._get_server_space_permissions(
        source_operations=_gateway(client), space_key="ENG"
    )

    assert access.is_public is False
    assert access.external_user_emails == {"alice@example.com"}
    assert access.external_user_group_ids == {"confluence-users"}
    client.get_all_space_permissions_server_rest.assert_called_once_with(
        space_key="ENG"
    )
    client.get_all_space_permissions_server.assert_not_called()


def test_dispatcher_falls_back_to_jsonrpc_for_pre_91() -> None:
    """DC < 9.1 has no REST endpoint; the dispatcher must fall back to the
    legacy JSON-RPC path (and produce identical-shape ExternalAccess).
    """
    client = _make_client(
        supports_rest=False,
        jsonrpc_permissions=[
            {
                "type": "VIEWSPACE",
                "spacePermissions": [
                    {"groupName": "confluence-users", "userName": None},
                ],
            }
        ],
    )

    access = space_access._get_server_space_permissions(
        source_operations=_gateway(client), space_key="ENG"
    )

    assert access.external_user_group_ids == {"confluence-users"}
    client.get_all_space_permissions_server.assert_called_once_with(space_key="ENG")
    client.get_all_space_permissions_server_rest.assert_not_called()


def test_dispatcher_falls_back_to_jsonrpc_when_rest_signals_unavailable() -> None:
    """If the version probe lies (or a custom build doesn't have the REST
    plugin), the REST call raises the typed unavailability signal and
    the dispatcher must fall back rather than blow up.
    """
    client = _make_client(
        supports_rest=True,
        rest_permissions=ConfluenceRestSpacePermissionsNotAvailableError(
            "404 from upstream"
        ),
        jsonrpc_permissions=[
            {
                "type": "VIEWSPACE",
                "spacePermissions": [{"groupName": "fallback-group", "userName": None}],
            }
        ],
    )

    access = space_access._get_server_space_permissions(
        source_operations=_gateway(client), space_key="ENG"
    )

    assert access.external_user_group_ids == {"fallback-group"}
    client.get_all_space_permissions_server_rest.assert_called_once()
    client.get_all_space_permissions_server.assert_called_once_with(space_key="ENG")


def test_rest_anonymous_endpoint_marks_public_when_env_var_set() -> None:
    """When the anonymous endpoint reports a 'read' grant AND
    CONFLUENCE_ANONYMOUS_ACCESS_IS_PUBLIC is set, the space surfaces as
    is_public=True. (No surrogate group is added.)

    Doesn't need patched_userkey_resolver because rest_permissions is
    empty -- there are no userKeys to resolve.
    """
    client = _make_client(
        supports_rest=True,
        rest_permissions=[],
        anonymous_permissions=[_anonymous_read_permission()],
    )

    with mock.patch.object(space_access, "CONFLUENCE_ANONYMOUS_ACCESS_IS_PUBLIC", True):
        access = space_access._get_server_space_permissions(
            source_operations=_gateway(client), space_key="ENG"
        )

    assert access.is_public is True
    assert access.external_user_emails == set()
    assert access.external_user_group_ids == set()


def test_rest_anonymous_endpoint_falls_back_to_all_users_group_when_env_unset() -> None:
    """Without the env var, the legacy behavior is to add the
    ALL_CONF_EMAILS group so authenticated Confluence users still see the
    space, but the surface isn't marked truly public. Mirror this on the
    REST path.

    Doesn't need patched_userkey_resolver because rest_permissions is
    empty -- there are no userKeys to resolve.
    """
    client = _make_client(
        supports_rest=True,
        rest_permissions=[],
        anonymous_permissions=[_anonymous_read_permission()],
    )

    with mock.patch.object(
        space_access, "CONFLUENCE_ANONYMOUS_ACCESS_IS_PUBLIC", False
    ):
        access = space_access._get_server_space_permissions(
            source_operations=_gateway(client), space_key="ENG"
        )

    assert access.is_public is False
    assert access.external_user_group_ids == {ALL_CONF_EMAILS_GROUP_NAME}


def test_rest_anonymous_endpoint_failure_does_not_break_explicit_grants(
    patched_userkey_resolver: dict[str, str | None],
) -> None:
    """If the anonymous endpoint blows up on a single space, that should
    not nuke the explicit user/group grants we already collected from the
    bulk endpoint -- we'd rather lose anonymous detection than lose the
    whole permission set.
    """
    patched_userkey_resolver["userkey-alice"] = "alice@example.com"
    client = _make_client(
        supports_rest=True,
        rest_permissions=[
            _read_permission_for_group("confluence-users"),
            _read_permission_for_user("userkey-alice"),
        ],
    )
    client.get_anonymous_space_permissions_server_rest.side_effect = RuntimeError(
        "anonymous endpoint flaked"
    )

    access = space_access._get_server_space_permissions(
        source_operations=_gateway(client), space_key="ENG"
    )

    assert access.is_public is False
    assert access.external_user_emails == {"alice@example.com"}
    assert access.external_user_group_ids == {"confluence-users"}


def test_rest_path_ignores_non_read_and_non_space_permissions(
    patched_userkey_resolver: dict[str, str | None],
) -> None:
    """The REST endpoint returns *all* operations for the space (read,
    update, delete, etc., across multiple targetTypes). Only space-level
    READ entries should contribute to permission sync.
    """
    patched_userkey_resolver["userkey-alice"] = "alice@example.com"
    client = _make_client(
        supports_rest=True,
        rest_permissions=[
            _read_permission_for_group("confluence-users"),
            _read_permission_for_user("userkey-alice"),
            {
                "operation": {
                    "targetType": "space",
                    "operationKey": "create",
                },
                "subject": {"type": "group", "name": "writers"},
                "spaceKey": "ENG",
                "spaceId": 131083,
            },
            {
                "operation": {"targetType": "page", "operationKey": "read"},
                "subject": {"type": "group", "name": "page-readers"},
                "spaceKey": "ENG",
                "spaceId": 131083,
            },
        ],
    )

    access = space_access._get_server_space_permissions(
        source_operations=_gateway(client), space_key="ENG"
    )

    assert access.external_user_emails == {"alice@example.com"}
    assert access.external_user_group_ids == {"confluence-users"}


def _page(page_id: str, space_key: str) -> dict[str, Any]:
    return {
        "id": page_id,
        "title": page_id,
        "_links": {"webui": f"/spaces/{space_key}/pages/{page_id}/Page"},
        "restrictions": {},
        "space": {"key": space_key, "name": space_key},
        "ancestors": [],
        "history": {"createdDate": "2023-01-01T12:00:00.000+0000"},
    }


@pytest.mark.usefixtures("enable_ee")
def test_perm_sync_reads_only_the_spaces_that_have_pages() -> None:
    """A site can have thousands of spaces outside the connector's scope. The
    sync must read the permissions of each space that holds a page one time,
    and of no other space."""
    client = _make_client(supports_rest=True)
    client.retrieve_confluence_spaces.side_effect = lambda **_: iter(
        [{"key": f"S{i}", "name": f"S{i}"} for i in range(20)]
    )
    client.get_all_space_permissions_server_rest.side_effect = lambda space_key: [
        _read_permission_for_group(f"readers-of-{space_key}", space_key)
    ]
    client.get_anonymous_space_permissions_server_rest.side_effect = lambda space_key: (
        [_anonymous_read_permission()] if space_key == "S7" else []
    )
    client.cql_paginate_all_expansions.side_effect = lambda **_: iter(
        [_page("1", "S3"), _page("2", "S7"), _page("3", "S3"), _page("4", "UNLISTED")]
    )
    connector = ConfluenceConnector(
        wiki_base=client._url, is_cloud=False, include_attachments=False
    )
    connector._source_operations = _gateway(client)

    with mock.patch.object(space_access, "CONFLUENCE_ANONYMOUS_ACCESS_IS_PUBLIC", True):
        access = {
            item.id.split("/")[-2]: item.external_access
            for batch in connector.retrieve_all_slim_docs_perm_sync()
            for item in batch
            if isinstance(item, SlimDocument)
        }

    assert access["1"] == access["3"]
    assert access["1"] is not None
    assert access["1"].external_user_group_ids == {"readers-of-S3"}
    assert access["1"].is_public is False
    assert access["2"] is not None
    assert access["2"].external_user_group_ids == {"readers-of-S7"}
    assert access["2"].is_public is True
    assert access["4"] is None
    read_spaces = [
        call.kwargs["space_key"]
        for call in client.get_all_space_permissions_server_rest.call_args_list
    ]
    assert read_spaces == ["S3", "S7"]
