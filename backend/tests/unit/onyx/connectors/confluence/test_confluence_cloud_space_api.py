"""Cloud space reads: the v2 API, and v1 for a scoped token that v2 refuses."""

import json
from typing import Any
from unittest import mock
from urllib.parse import parse_qs, urlparse

import pytest
import requests
from atlassian.errors import ApiError

from ee.onyx.external_permissions.confluence.space_access import get_space_permission
from onyx.connectors.confluence.source_operations import (
    ConfluenceRetriesExhaustedError,
    ConfluenceSourceOperations,
    ConfluenceSpaceNotFoundError,
    ConfluenceSpacePermissionsVariant,
    _OnyxConfluence,
)
from onyx.connectors.interfaces import CredentialsProviderInterface
from tests.unit.onyx.connectors.confluence.confluence_gateway_fakes import (
    gateway_with_client,
)

_SITE_API = "https://example.atlassian.net/wiki"
_SPACE_ID = "42"
_PERMISSIONS_PATH = f"api/v2/spaces/{_SPACE_ID}/permissions"
_GROUP_NAMES = {"g-1": "Engineering", "g-2": "support"}
_USERS = {
    "u-1": {"accountId": "u-1", "email": "ada@example.com"},
    "u-hidden": {"accountId": "u-hidden", "email": ""},
}


def _assignment(
    kind: str, principal_id: str, operation: str = "read", target: str = "space"
) -> dict[str, Any]:
    return {
        "id": "1",
        "principal": {"type": kind, "id": principal_id},
        "operation": {"key": operation, "targetType": target},
    }


class _FakeSdk:
    """The SDK client of a site with one space, ENG. ``overrides`` maps a path
    to the status or body that it answers with."""

    def __init__(
        self,
        permission_pages: list[list[dict[str, Any]]] | None = None,
        overrides: dict[str, int | Any] | None = None,
    ) -> None:
        self.url = _SITE_API
        self.get_space = mock.Mock(side_effect=AssertionError("v1 space read"))
        self.paths: list[str] = []
        self._permission_pages = permission_pages or [[]]
        self._overrides = overrides or {}

    def get(self, url: str, advanced_mode: bool = False) -> Any:
        self.paths.append(url)
        parsed = urlparse(url)
        query = {key: values[0] for key, values in parse_qs(parsed.query).items()}
        body = self._overrides.get(parsed.path)
        if body is None:
            body = self._body(parsed.path, query)
        response = requests.Response()
        response.status_code = body if isinstance(body, int) else 200
        response._content = b"" if isinstance(body, int) else json.dumps(body).encode()
        if advanced_mode:
            return response
        response.raise_for_status()
        return body

    def _body(self, path: str, query: dict[str, str]) -> int | dict[str, Any]:
        if path == "api/v2/spaces":
            space = {"id": _SPACE_ID, "key": "ENG", "name": "Engineering space"}
            matches = query.get("keys", "ENG").casefold() == "eng"
            return {"results": [space] if matches else [], "_links": {}}
        if path == _PERMISSIONS_PATH:
            page = int(query.get("cursor", "0"))
            has_next = page + 1 < len(self._permission_pages)
            next_link = f"/wiki/{_PERMISSIONS_PATH}?limit=250&cursor={page + 1}"
            return {
                "results": self._permission_pages[page],
                "_links": {"next": next_link} if has_next else {},
            }
        if path == "rest/api/group/by-id" and query["id"] in _GROUP_NAMES:
            return {"id": query["id"], "name": _GROUP_NAMES[query["id"]]}
        if path == "rest/api/user" and query["accountId"] in _USERS:
            return _USERS[query["accountId"]]
        return 404


def _gateway(sdk: _FakeSdk, scoped_token: bool = False) -> ConfluenceSourceOperations:
    provider = mock.MagicMock(spec=CredentialsProviderInterface)
    provider.is_dynamic.return_value = False
    provider.get_credentials.return_value = {"confluence_access_token": "token"}
    client = _OnyxConfluence(
        is_cloud=True,
        url=_SITE_API,
        credentials_provider=provider,
        scoped_token=scoped_token,
        scoped_api_url="https://api.atlassian.com/ex/confluence/cloud-id/wiki",
    )
    client._confluence = sdk  # ty: ignore[invalid-assignment]
    client._kwargs = client.shared_base_kwargs
    return gateway_with_client(client, is_cloud=True)


def _access(sdk: _FakeSdk) -> tuple[set[str], set[str], bool]:
    access = get_space_permission(_gateway(sdk), "ENG", is_cloud=True)
    return (
        access.external_user_emails,
        access.external_user_group_ids,
        access.is_public,
    )


def test_get_space_reads_v2() -> None:
    sdk = _FakeSdk()

    space = _gateway(sdk).get_space(space_key="eng")

    assert space["name"] == "Engineering space"
    assert sdk.paths == ["api/v2/spaces?keys=eng"]


def test_get_space_raises_when_v2_lists_no_such_space() -> None:
    with pytest.raises(ConfluenceSpaceNotFoundError):
        _gateway(_FakeSdk()).get_space(space_key="~nobody")


def test_permission_sync_reads_users_and_groups_from_every_page() -> None:
    sdk = _FakeSdk(
        [
            [_assignment("group", "g-1"), _assignment("user", "u-1")],
            [_assignment("group", "g-2"), _assignment("group", "g-1")],
        ]
    )

    assert _access(sdk) == ({"ada@example.com"}, {"Engineering", "support"}, False)
    # One lookup for each principal, however often it occurs.
    assert sdk.paths.count("rest/api/group/by-id?id=g-1") == 1


def test_anonymous_view_access_makes_a_space_public() -> None:
    sdk = _FakeSdk([[_assignment("access-class", "ANONYMOUS")]])

    assert _access(sdk) == (set(), set(), True)


@pytest.mark.parametrize(
    "assignment",
    [
        _assignment("access-class", "ANONYMOUS", operation="export_content"),
        _assignment("access-class", "ANONYMOUS", target="page"),
        _assignment("access-class", "ALL_LICENSED_USERS"),
        _assignment("access-class", ""),
        _assignment("role", "r-1"),
        _assignment("user", "ANONYMOUS"),
        _assignment("group", "g-1", operation="create", target="page"),
        _assignment("group", "g-deleted"),
        _assignment("user", "u-hidden"),
        {"id": "1", "operation": {"key": "read", "targetType": "space"}},
        {"id": "1", "principal": {"type": "group", "id": "g-1"}},
    ],
)
def test_an_assignment_that_is_not_known_view_access_gives_none(
    assignment: dict[str, Any],
) -> None:
    assert _access(_FakeSdk([[assignment]])) == (set(), set(), False)


def test_a_space_with_no_assignments_is_not_public() -> None:
    assert _access(_FakeSdk()) == (set(), set(), False)


@pytest.mark.parametrize(
    "path", ["api/v2/spaces", _PERMISSIONS_PATH, "rest/api/group/by-id"]
)
def test_a_refused_read_fails_the_sync(path: str) -> None:
    sdk = _FakeSdk([[_assignment("group", "g-1")]], overrides={path: 401})

    with pytest.raises(requests.HTTPError):
        _access(sdk)


@pytest.mark.parametrize("path", ["api/v2/spaces", _PERMISSIONS_PATH])
def test_a_body_without_results_fails_the_sync(path: str) -> None:
    sdk = _FakeSdk([[_assignment("group", "g-1")]], overrides={path: {"message": "?"}})

    with pytest.raises(ConfluenceRetriesExhaustedError):
        _access(sdk)


@pytest.mark.parametrize("status", [401, 403])
def test_a_scoped_token_that_v2_refuses_reads_v1(status: int) -> None:
    v1_space = {"key": "ENG", "permissions": [{"operation": {"operation": "read"}}]}
    v1_list = {"results": [{"key": "ENG"}], "_links": {}}
    sdk = _FakeSdk(overrides={"api/v2/spaces": status, "rest/api/space": v1_list})
    sdk.get_space = mock.Mock(return_value=v1_space)
    gateway = _gateway(sdk, scoped_token=True)

    assert [space["key"] for space in gateway.list_spaces()] == ["ENG"]
    assert gateway.get_space(space_key="ENG") == v1_space
    assert (
        gateway.get_space_permissions(
            variant=ConfluenceSpacePermissionsVariant.CLOUD, space_key="ENG"
        )
        == v1_space["permissions"]
    )


def test_the_v1_fallback_translates_the_sdk_errors() -> None:
    sdk = _FakeSdk(overrides={"api/v2/spaces": 401})
    gateway = _gateway(sdk, scoped_token=True)
    variant = ConfluenceSpacePermissionsVariant.CLOUD

    sdk.get_space = mock.Mock(side_effect=ApiError("no such space"))
    with pytest.raises(ConfluenceSpaceNotFoundError):
        gateway.get_space(space_key="ENG")
    with pytest.raises(ConfluenceSpaceNotFoundError):
        gateway.get_space_permissions(variant=variant, space_key="ENG")

    sdk.get_space = mock.Mock(return_value=None)
    with pytest.raises(ConfluenceRetriesExhaustedError):
        gateway.get_space(space_key="ENG")
    with pytest.raises(ConfluenceRetriesExhaustedError):
        gateway.get_space_permissions(variant=variant, space_key="ENG")
