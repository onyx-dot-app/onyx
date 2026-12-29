"""The mock ServiceNow instance answers as an instance does for the cases the
connector depends on: per-user access, short pages, faults and OAuth."""

import base64
import hashlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.integration.mock_services.mock_servicenow_server.mock_servicenow.app import (
    app,
)
from tests.integration.mock_services.mock_servicenow_server.mock_servicenow.launcher import (
    start_mock_servicenow,
)

KB = "b" * 32
OPEN_ARTICLE = "e" * 31 + "1"
GROUP_ARTICLE = "e" * 31 + "2"
RETIRED_ARTICLE = "e" * 31 + "3"
GROUP_CRITERIA = "c" * 32
REDIRECT_URI = "https://onyx.example.com/callback"

SEED: dict[str, Any] = {
    "users": [
        {
            "user_name": "admin",
            "sys_id": "a" * 32,
            "password": "pw",
            "roles": ["admin"],
        },
        {"user_name": "alice", "sys_id": "1" * 32, "password": "pw", "groups": ["G"]},
        {"user_name": "bob", "sys_id": "2" * 32, "password": "pw"},
        {
            "user_name": "svc",
            "sys_id": "3" * 32,
            "password": "pw",
            "web_service_only": True,
        },
    ],
    "criteria": [{"sys_id": GROUP_CRITERIA, "groups": ["G"]}],
    "knowledge_bases": [{"sys_id": KB, "title": "IT"}],
    "articles": [
        {
            "sys_id": OPEN_ARTICLE,
            "number": "KB1",
            "kb_knowledge_base": KB,
            "text": "open",
        },
        {
            "sys_id": GROUP_ARTICLE,
            "number": "KB2",
            "kb_knowledge_base": KB,
            "text": "group only",
            "can_read_user_criteria": [GROUP_CRITERIA],
        },
        {
            "sys_id": RETIRED_ARTICLE,
            "number": "KB3",
            "kb_knowledge_base": KB,
            "workflow_state": "retired",
        },
    ],
    "oauth_clients": [
        {
            "client_id": "client",
            "client_secret": "secret",
            "redirect_uris": [REDIRECT_URI],
            "pkce_required": True,
            "rotate_refresh_tokens": True,
            "run_as_user": "admin",
        }
    ],
}


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(app, base_url="https://mock.example.com") as test_client:
        test_client.post("/_mock/reset").raise_for_status()
        test_client.post("/_mock/seed", json=SEED).raise_for_status()
        yield test_client


def _basic(user: str) -> dict[str, str]:
    return {
        "Authorization": "Basic " + base64.b64encode(f"{user}:pw".encode()).decode()
    }


def _ids(response: Any) -> list[str]:
    return [row["sys_id"] for row in response.json()["result"]]


def test_user_criteria_filter_rows_per_user(client: TestClient) -> None:
    query = {"sysparm_query": f"sys_idIN{OPEN_ARTICLE},{GROUP_ARTICLE}"}
    alice = client.get(
        "/api/now/table/kb_knowledge", params=query, headers=_basic("alice")
    )
    bob = client.get("/api/now/table/kb_knowledge", params=query, headers=_basic("bob"))
    assert _ids(alice) == [OPEN_ARTICLE, GROUP_ARTICLE]
    assert _ids(bob) == [OPEN_ARTICLE]
    denied = client.get(
        f"/api/now/table/kb_knowledge/{GROUP_ARTICLE}", headers=_basic("bob")
    )
    assert denied.status_code == 404
    assert denied.json()["error"]["message"] == "No Record found"


def test_criteria_change_at_runtime_keeps_the_update_time(client: TestClient) -> None:
    def updated_on() -> str:
        row = client.get(
            f"/api/now/table/kb_knowledge/{GROUP_ARTICLE}", headers=_basic("admin")
        ).json()["result"]
        return row["sys_updated_on"]

    before = updated_on()
    client.patch(
        f"/_mock/criteria/{GROUP_CRITERIA}", json={"groups": ["other"]}
    ).raise_for_status()
    alice_view = client.get(
        f"/api/now/table/kb_knowledge/{GROUP_ARTICLE}", headers=_basic("alice")
    )
    assert alice_view.status_code == 404
    assert updated_on() == before


def test_field_acl_blanks_the_field(client: TestClient) -> None:
    client.post(
        "/_mock/seed",
        json={
            **SEED,
            "field_acls": [
                {
                    "sys_id": "f" * 32,
                    "table": "kb_knowledge",
                    "field": "text",
                    "roles": ["itil"],
                }
            ],
        },
    ).raise_for_status()
    row = client.get(
        f"/api/now/table/kb_knowledge/{OPEN_ARTICLE}", headers=_basic("bob")
    ).json()["result"]
    assert row["text"] == ""
    admin_row = client.get(
        f"/api/now/table/kb_knowledge/{OPEN_ARTICLE}", headers=_basic("admin")
    ).json()["result"]
    assert admin_row["text"] == "open"


def test_acl_filter_makes_short_pages_with_a_next_link(client: TestClient) -> None:
    params = {"sysparm_query": "ORDERBYsys_id", "sysparm_limit": "2"}
    first = client.get(
        "/api/now/table/kb_knowledge", params=params, headers=_basic("bob")
    )
    # Rows 1 and 2 are on the page; bob reads only row 1.
    assert _ids(first) == [OPEN_ARTICLE]
    assert first.headers["X-Total-Count"] == "3"
    assert "sysparm_offset=2" in first.headers["Link"]
    last = client.get(
        "/api/now/table/kb_knowledge",
        params={**params, "sysparm_offset": "2"},
        headers=_basic("bob"),
    )
    assert _ids(last) == [RETIRED_ARTICLE]
    assert "Link" not in last.headers


def test_paging_controls_force_empty_pages(client: TestClient) -> None:
    client.post("/_mock/paging", json={"empty_pages_at": [0]}).raise_for_status()
    page = client.get(
        "/api/now/table/kb_knowledge",
        params={"sysparm_limit": "1"},
        headers=_basic("admin"),
    )
    assert _ids(page) == []
    assert "sysparm_offset=1" in page.headers["Link"]


def test_unknown_query_term_is_refused(client: TestClient) -> None:
    response = client.get(
        "/api/now/table/kb_knowledge",
        params={"sysparm_query": "no_such_field=1"},
        headers=_basic("admin"),
    )
    assert response.status_code == 400


def test_admin_tables_are_forbidden_to_other_users(client: TestClient) -> None:
    assert (
        client.get("/api/now/table/sys_security_acl", headers=_basic("bob")).status_code
        == 403
    )
    assert (
        client.get(
            "/api/now/table/sys_security_acl", headers=_basic("admin")
        ).status_code
        == 200
    )


def test_faults_hit_count_times_and_are_counted(client: TestClient) -> None:
    client.post(
        "/_mock/faults",
        json={
            "match": {"table": "kb_knowledge", "user_name": "bob"},
            "response": {"status": 429, "headers": {"Retry-After": "3"}},
            "count": 1,
        },
    ).raise_for_status()
    limited = client.get("/api/now/table/kb_knowledge", headers=_basic("bob"))
    assert limited.status_code == 429
    assert limited.headers["Retry-After"] == "3"
    assert (
        client.get("/api/now/table/kb_knowledge", headers=_basic("bob")).status_code
        == 200
    )
    assert client.get("/_mock/stats").json()["fault_hits"] == 1


def test_stats_record_id_batches_and_fields(client: TestClient) -> None:
    client.get(
        "/api/now/table/kb_knowledge",
        params={"sysparm_query": f"sys_idIN{OPEN_ARTICLE}", "sysparm_fields": "sys_id"},
        headers=_basic("bob"),
    )
    stats = client.get("/_mock/stats", params={"user_name": "bob"}).json()
    assert stats["id_batches"] == [
        {"user_name": "bob", "table": "kb_knowledge", "size": 1}
    ]
    assert stats["fields_by_user"]["bob"]["kb_knowledge"] == ["sys_id"]


def _pkce() -> tuple[str, str]:
    verifier = "v" * 64
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def _sign_in(client: TestClient, user: str, challenge: str) -> str:
    """The code of a sign-in through the login form."""
    params = {
        "response_type": "code",
        "client_id": "client",
        "redirect_uri": REDIRECT_URI,
        "state": "s",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    form = client.get("/oauth_auth.do", params=params)
    assert 'id="user_name"' in form.text
    redirect = client.post(
        "/oauth_auth.do",
        data={**params, "user_name": user, "user_password": "pw"},
        follow_redirects=False,
    )
    assert redirect.status_code == 302, redirect.text
    query = parse_qs(urlsplit(redirect.headers["location"]).query)
    assert query["state"] == ["s"]
    return query["code"][0]


def test_authorization_code_refresh_rotation_and_revoke(client: TestClient) -> None:
    verifier, challenge = _pkce()
    code = _sign_in(client, "alice", challenge)
    tokens = client.post(
        "/oauth_token.do",
        data={
            "grant_type": "authorization_code",
            "client_id": "client",
            "client_secret": "secret",
            "code": code,
            "redirect_uri": REDIRECT_URI,
            "code_verifier": verifier,
        },
    ).json()
    assert tokens["scope"] == "useraccount"
    bearer = {"Authorization": f"Bearer {tokens['access_token']}"}
    assert _ids(
        client.get(
            "/api/now/table/kb_knowledge",
            params={"sysparm_query": f"sys_idIN{GROUP_ARTICLE}"},
            headers=bearer,
        )
    ) == [GROUP_ARTICLE]

    refreshed = client.post(
        "/oauth_token.do",
        data={"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]},
        auth=("client", "secret"),
    ).json()
    assert refreshed["refresh_token"] != tokens["refresh_token"]

    client.post(
        f"/_mock/refresh-tokens/{refreshed['refresh_token']}/revoke"
    ).raise_for_status()
    after_revoke = client.post(
        "/oauth_token.do",
        data={
            "grant_type": "refresh_token",
            "refresh_token": refreshed["refresh_token"],
        },
        auth=("client", "secret"),
    )
    assert after_revoke.status_code == 401
    assert after_revoke.json()["error"] == "invalid_grant"


def test_web_service_only_user_cannot_sign_in(client: TestClient) -> None:
    _, challenge = _pkce()
    response = client.post(
        "/oauth_auth.do",
        data={
            "response_type": "code",
            "client_id": "client",
            "redirect_uri": REDIRECT_URI,
            "code_challenge": challenge,
            "user_name": "svc",
            "user_password": "pw",
        },
        follow_redirects=False,
    )
    assert response.status_code == 200
    assert "Web service access only" in response.text


def test_next_user_skips_the_form_and_expired_token_fails(client: TestClient) -> None:
    _, challenge = _pkce()
    client.post("/_mock/oauth/next-user", json={"user_name": "bob"}).raise_for_status()
    redirect = client.get(
        "/oauth_auth.do",
        params={
            "response_type": "code",
            "client_id": "client",
            "redirect_uri": REDIRECT_URI,
            "code_challenge": challenge,
        },
        follow_redirects=False,
    )
    assert redirect.status_code == 302
    client.post(
        "/_mock/tokens", json={"user_name": "bob", "access_token": "fixed"}
    ).raise_for_status()
    bearer = {"Authorization": "Bearer fixed"}
    assert client.get("/api/now/table/kb_knowledge", headers=bearer).status_code == 200
    client.post("/_mock/tokens/fixed/expire").raise_for_status()
    assert client.get("/api/now/table/kb_knowledge", headers=bearer).status_code == 401


def test_client_credentials_acts_as_the_run_as_user(client: TestClient) -> None:
    answer = client.post(
        "/oauth_token.do",
        data={"grant_type": "client_credentials"},
        auth=("client", "secret"),
    ).json()
    assert "refresh_token" not in answer
    rows = client.get(
        "/api/now/table/sys_security_acl",
        headers={"Authorization": f"Bearer {answer['access_token']}"},
    )
    assert rows.status_code == 200


def test_generate_is_deterministic(client: TestClient) -> None:
    first = client.post("/_mock/generate", json={"seed": 7, "articles": 20}).json()
    second = client.post("/_mock/generate", json={"seed": 7, "articles": 20}).json()
    assert first == second
    assert len(first["articles"]) == 20


def test_launcher_serves_https_with_its_own_ca(tmp_path: Path) -> None:
    mock = start_mock_servicenow(tmp_path)
    try:
        assert mock.client.get("/health").json() == {"status": "ok"}
        assert mock.ca_file.read_bytes() in mock.ca_bundle.read_bytes()
        with pytest.raises(httpx.ConnectError):
            httpx.get(f"{mock.url}/health", verify=True, timeout=5)
    finally:
        mock.stop()
