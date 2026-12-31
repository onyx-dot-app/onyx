"""The mock Notion server (personal index, N1): visibility per connection,
the page picker, runtime changes, faults, rate limits, counters and OAuth.
The server runs in-process with FastAPI's TestClient."""

import base64
from collections.abc import Iterator
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from tests.integration.mock_services.mock_notion_server.mock_notion.app import app

_ROOT = "11111111-1111-4111-8111-111111111111"
_CHILD = "22222222-2222-4222-8222-222222222222"
_PRIVATE = "33333333-3333-4333-8333-333333333333"
_DB = "44444444-4444-4444-8444-444444444444"
_ROW = "55555555-5555-4555-8555-555555555555"
_IN_TOGGLE = "66666666-6666-4666-8666-666666666666"
_TOGGLE = "77777777-7777-4777-8777-777777777777"
_VIEW_ONLY = "88888888-8888-4888-8888-888888888888"

_CORPUS: dict[str, Any] = {
    "workspace": {"id": "99999999-9999-4999-8999-999999999999", "name": "Acme"},
    "members": [
        {"id": "alice", "email": "alice@example.com", "name": "Alice"},
        {"id": "bob", "email": "bob@example.com", "name": "Bob"},
    ],
    "databases": [{"id": _DB, "title": "Tasks", "parent": _ROOT}],
    "pages": [
        {
            "id": _ROOT,
            "title": "Root",
            "text": ["Hello."],
            "blocks": [
                {
                    "id": _TOGGLE,
                    "type": "toggle",
                    "toggle": {"rich_text": []},
                }
            ],
            "access": {"alice": "full", "bob": "full"},
        },
        {"id": _CHILD, "title": "Child", "parent": _ROOT, "text": ["Child text."]},
        {"id": _IN_TOGGLE, "title": "In toggle", "parent": _TOGGLE},
        {"id": _ROW, "title": "Row", "parent": _DB},
        {
            "id": _PRIVATE,
            "title": "Private",
            "text": ["Secret."],
            "access": {"alice": "full"},
        },
        {"id": _VIEW_ONLY, "title": "View only", "access": {"bob": "view"}},
    ],
}


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        assert test_client.post("/_mock/reset").status_code == 200
        assert (
            test_client.post("/_mock/corpus", json={"corpus": _CORPUS}).status_code
            == 200
        )
        yield test_client


def _connect(client: TestClient, member: str, shared: list[str]) -> str:
    response = client.post(
        "/_mock/connections",
        json={"kind": "public", "member_id": member, "shared_ids": shared},
    )
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Notion-Version": "2026-03-11"}


def _search_ids(client: TestClient, token: str, object_type: str = "page") -> set[str]:
    ids: set[str] = set()
    cursor: str | None = None
    while True:
        body: dict[str, Any] = {
            "filter": {"property": "object", "value": object_type},
            "page_size": 2,
        }
        if cursor:
            body["start_cursor"] = cursor
        response = client.post("/v1/search", json=body, headers=_auth(token))
        assert response.status_code == 200, response.text
        data = response.json()
        ids.update(item["id"] for item in data["results"])
        if not data["has_more"]:
            return ids
        cursor = data["next_cursor"]


def test_connection_reads_shared_pages_and_descendants(client: TestClient) -> None:
    alice = _connect(client, "alice", [_ROOT])

    assert _search_ids(client, alice) == {_ROOT, _CHILD, _IN_TOGGLE, _ROW}
    assert client.get(f"/v1/pages/{_CHILD}", headers=_auth(alice)).status_code == 200
    # Ids without dashes work, as in Notion.
    no_dashes = _CHILD.replace("-", "")
    assert client.get(f"/v1/pages/{no_dashes}", headers=_auth(alice)).status_code == 200
    not_shared = client.get(f"/v1/pages/{_PRIVATE}", headers=_auth(alice))
    assert not_shared.status_code == 404
    assert not_shared.json()["code"] == "object_not_found"


def test_each_member_connection_is_separate(client: TestClient) -> None:
    _connect(client, "alice", [_PRIVATE])
    bob = _connect(client, "bob", [_ROOT])

    assert client.get(f"/v1/pages/{_PRIVATE}", headers=_auth(bob)).status_code == 404

    client.post("/_mock/settings", json={"connection_per_user": False})
    assert client.get(f"/v1/pages/{_PRIVATE}", headers=_auth(bob)).status_code == 200


def test_picker_refuses_pages_without_full_access(client: TestClient) -> None:
    refused = client.post(
        "/_mock/connections",
        json={"kind": "public", "member_id": "bob", "shared_ids": [_VIEW_ONLY]},
    )
    assert refused.status_code == 400
    grant = client.post(
        "/_mock/oauth/next-grant", json={"member_id": "bob", "page_ids": [_VIEW_ONLY]}
    )
    assert grant.status_code == 400
    forced = client.post(
        "/_mock/connections",
        json={
            "kind": "public",
            "member_id": "bob",
            "shared_ids": [_VIEW_ONLY],
            "force": True,
        },
    )
    assert forced.status_code == 200


def test_runtime_share_and_member_access_changes(client: TestClient) -> None:
    alice = _connect(client, "alice", [_ROOT])

    client.post(f"/_mock/connections/{alice}/shares", json={"remove": [_ROOT]})
    assert client.get(f"/v1/pages/{_CHILD}", headers=_auth(alice)).status_code == 404
    client.post(f"/_mock/connections/{alice}/shares", json={"add": [_ROOT]})
    assert client.get(f"/v1/pages/{_CHILD}", headers=_auth(alice)).status_code == 200

    client.post(
        "/_mock/members/alice/access", json={"object_ids": [_CHILD], "level": "none"}
    )
    assert client.get(f"/v1/pages/{_CHILD}", headers=_auth(alice)).status_code == 404

    client.post("/_mock/settings", json={"connection_follows_member_access": False})
    assert client.get(f"/v1/pages/{_CHILD}", headers=_auth(alice)).status_code == 200


def test_trash_and_delete(client: TestClient) -> None:
    alice = _connect(client, "alice", [_ROOT])

    client.post(f"/_mock/objects/{_CHILD}", json={"in_trash": True})
    trashed = client.get(f"/v1/pages/{_CHILD}", headers=_auth(alice))
    assert trashed.status_code == 200
    assert trashed.json()["in_trash"] is True
    assert _CHILD not in _search_ids(client, alice)

    client.post(f"/_mock/objects/{_CHILD}", json={"delete": True})
    assert client.get(f"/v1/pages/{_CHILD}", headers=_auth(alice)).status_code == 404


def test_blocks_endpoint_and_parents(client: TestClient) -> None:
    alice = _connect(client, "alice", [_ROOT])

    page_block = client.get(f"/v1/blocks/{_ROOT}", headers=_auth(alice)).json()
    assert page_block["type"] == "child_page"
    db_block = client.get(f"/v1/blocks/{_DB}", headers=_auth(alice)).json()
    assert db_block["type"] == "child_database"
    in_toggle = client.get(f"/v1/pages/{_IN_TOGGLE}", headers=_auth(alice)).json()
    assert in_toggle["parent"] == {"type": "block_id", "block_id": _TOGGLE}
    toggle = client.get(f"/v1/blocks/{_TOGGLE}", headers=_auth(alice)).json()
    assert toggle["parent"] == {"type": "page_id", "page_id": _ROOT}
    row = client.get(f"/v1/pages/{_ROW}", headers=_auth(alice)).json()
    assert row["parent"]["type"] == "data_source_id"
    assert row["parent"]["database_id"] == _DB

    children = client.get(f"/v1/blocks/{_ROOT}/children", headers=_auth(alice)).json()
    types = [block["type"] for block in children["results"]]
    assert types == ["paragraph", "toggle", "child_database", "child_page"]

    client.post(
        "/_mock/settings", json={"blocks_endpoint_for_pages_and_databases": False}
    )
    assert client.get(f"/v1/blocks/{_ROOT}", headers=_auth(alice)).status_code == 404


def test_search_switches(client: TestClient) -> None:
    alice = _connect(client, "alice", [_ROOT])

    client.post("/_mock/settings", json={"search_returns_descendants": False})
    assert _search_ids(client, alice) == {_ROOT}
    client.post(
        "/_mock/settings",
        json={"search_returns_descendants": True, "search_omit_ids": [_CHILD]},
    )
    assert _CHILD not in _search_ids(client, alice)
    client.post("/_mock/settings", json={"search_omit_ids": [], "search_lag_s": 3600})
    assert _search_ids(client, alice) == set()
    data_sources = _search_ids(client, alice, "data_source")
    assert data_sources == set()


def test_faults_and_counters(client: TestClient) -> None:
    alice = _connect(client, "alice", [_ROOT])
    client.post(
        "/_mock/faults",
        json={
            "rules": [
                {
                    "token": alice,
                    "path_regex": "/v1/pages/",
                    "count": 2,
                    "retry_after_s": 7,
                }
            ]
        },
    )

    first = client.get(f"/v1/pages/{_ROOT}", headers=_auth(alice))
    assert first.status_code == 429
    assert first.headers["Retry-After"] == "7"
    assert first.json()["code"] == "rate_limited"
    assert client.get(f"/v1/pages/{_ROOT}", headers=_auth(alice)).status_code == 429
    assert client.get(f"/v1/pages/{_ROOT}", headers=_auth(alice)).status_code == 200

    client.post("/_mock/faults", json={"rules": [{"status": 529, "count": None}]})
    overloaded = client.get("/v1/users/me", headers=_auth(alice))
    assert overloaded.status_code == 529
    assert overloaded.json()["code"] == "service_overload"
    client.delete("/_mock/faults")

    stats = client.get("/_mock/stats", params={"token": alice}).json()
    (alice_stats,) = stats["connections"]
    assert alice_stats["member_id"] == "alice"
    assert alice_stats["total"] == 4
    assert alice_stats["rate_limited"] == 2
    assert alice_stats["by_route"]["GET /v1/pages/{page_id}"] == 3


def test_rate_limit_per_connection(client: TestClient) -> None:
    alice = _connect(client, "alice", [_ROOT])
    bob = _connect(client, "bob", [_ROOT])
    client.post(
        "/_mock/settings",
        json={
            "rate_limits_enabled": True,
            "connection_rps": 0.01,
            "connection_burst": 2,
        },
    )

    statuses = [
        client.get("/v1/users/me", headers=_auth(alice)).status_code for _ in range(3)
    ]
    assert statuses == [200, 200, 429]
    limited = client.get("/v1/users/me", headers=_auth(alice))
    assert int(limited.headers["Retry-After"]) >= 1
    # Bob's connection has its own budget.
    assert client.get("/v1/users/me", headers=_auth(bob)).status_code == 200

    client.post(
        "/_mock/settings",
        json={"connection_rps": 100, "workspace_rps": 0.01, "workspace_burst": 1},
    )
    assert client.get("/v1/users/me", headers=_auth(bob)).status_code == 200
    assert client.get("/v1/users/me", headers=_auth(alice)).status_code == 429


def test_revoke_and_expire(client: TestClient) -> None:
    alice = _connect(client, "alice", [_ROOT])
    client.post(f"/_mock/tokens/{alice}/revoke")
    revoked = client.get("/v1/users/me", headers=_auth(alice))
    assert revoked.status_code == 401
    assert revoked.json()["code"] == "unauthorized"

    bob = _connect(client, "bob", [_ROOT])
    client.post(f"/_mock/tokens/{bob}/expire")
    assert client.get("/v1/users/me", headers=_auth(bob)).status_code == 401


def _basic() -> dict[str, str]:
    raw = base64.b64encode(b"mock-notion-client:mock-notion-secret").decode()
    return {"Authorization": f"Basic {raw}"}


def _sign_in(client: TestClient, member: str, pages: list[str]) -> dict[str, Any]:
    client.post(
        "/_mock/oauth/next-grant", json={"member_id": member, "page_ids": pages}
    )
    redirect = client.get(
        "/v1/oauth/authorize",
        params={
            "client_id": "mock-notion-client",
            "redirect_uri": "https://onyx.example/callback",
            "response_type": "code",
            "owner": "user",
            "state": "s1",
        },
        follow_redirects=False,
    )
    assert redirect.status_code == 302
    query = parse_qs(urlparse(redirect.headers["location"]).query)
    assert query["state"] == ["s1"]
    # A form body, as Onyx's token exchange sends it.
    token = client.post(
        "/v1/oauth/token",
        data={
            "grant_type": "authorization_code",
            "code": query["code"][0],
            "redirect_uri": "https://onyx.example/callback",
        },
        headers=_basic(),
    )
    assert token.status_code == 200, token.text
    return token.json()


def test_oauth_sign_in_refresh_and_new_sign_in(client: TestClient) -> None:
    client.post("/_mock/settings", json={"access_token_ttl_s": 3600})
    first = _sign_in(client, "alice", [_PRIVATE])
    assert first["workspace_id"] == "99999999-9999-4999-8999-999999999999"
    assert first["expires_in"] == 3600
    token = first["access_token"]
    assert client.get(f"/v1/pages/{_PRIVATE}", headers=_auth(token)).status_code == 200

    refreshed = client.post(
        "/v1/oauth/token",
        json={"grant_type": "refresh_token", "refresh_token": first["refresh_token"]},
        headers=_basic(),
    ).json()
    assert refreshed["refresh_token"] != first["refresh_token"]
    assert client.get("/v1/users/me", headers=_auth(token)).status_code == 401
    old_refresh = client.post(
        "/v1/oauth/token",
        json={"grant_type": "refresh_token", "refresh_token": first["refresh_token"]},
        headers=_basic(),
    )
    assert old_refresh.status_code == 400

    # A new sign-in replaces the shared pages of the same connection.
    second = _sign_in(client, "alice", [_ROOT])
    assert second["bot_id"] == first["bot_id"]
    new_token = second["access_token"]
    assert (
        client.get(f"/v1/pages/{_PRIVATE}", headers=_auth(new_token)).status_code == 404
    )
    assert client.get(f"/v1/pages/{_ROOT}", headers=_auth(new_token)).status_code == 200


def test_new_sign_in_heals_a_revoked_connection(client: TestClient) -> None:
    first = _sign_in(client, "alice", [_ROOT])
    client.post(f"/_mock/tokens/{first['access_token']}/revoke")
    assert (
        client.get("/v1/users/me", headers=_auth(first["access_token"])).status_code
        == 401
    )

    second = _sign_in(client, "alice", [_ROOT])

    assert second["bot_id"] == first["bot_id"]
    token = second["access_token"]
    assert client.get("/v1/users/me", headers=_auth(token)).status_code == 200
    assert client.get(f"/v1/pages/{_ROOT}", headers=_auth(token)).status_code == 200


def test_oauth_body_format_and_client_checks(client: TestClient) -> None:
    client.post("/_mock/settings", json={"token_body_formats": ["json"]})
    refused = client.post(
        "/v1/oauth/token", data={"grant_type": "refresh_token"}, headers=_basic()
    )
    assert refused.status_code == 400
    bad_client = client.post(
        "/v1/oauth/token", json={"grant_type": "refresh_token"}, headers={}
    )
    assert bad_client.status_code == 401

    client.post("/_mock/oauth/next-grant", json={"member_id": "alice", "deny": True})
    denied = client.get(
        "/v1/oauth/authorize",
        params={
            "client_id": "mock-notion-client",
            "redirect_uri": "https://onyx.example/callback",
            "response_type": "code",
            "owner": "user",
        },
        follow_redirects=False,
    )
    assert "error=access_denied" in denied.headers["location"]


def test_generated_corpus(client: TestClient) -> None:
    summary = client.post(
        "/_mock/corpus",
        json={"generate": {"seed": 3, "members": 2, "top_pages": 2, "depth": 1}},
    ).json()
    pages = [obj for obj in summary["objects"] if obj["kind"] == "page"]
    # 2 top pages, 2 children each, 3 rows.
    assert len(pages) == 2 + 4 + 3
    tops = [obj["id"] for obj in pages if obj["parent_id"] is None]
    member = summary["members"][0]["id"]
    token = _connect(client, member, tops)
    assert len(_search_ids(client, token)) == len(pages)
    again = client.post(
        "/_mock/corpus",
        json={"generate": {"seed": 3, "members": 2, "top_pages": 2, "depth": 1}},
    ).json()
    assert [obj["id"] for obj in again["objects"]] == [
        obj["id"] for obj in summary["objects"]
    ]
