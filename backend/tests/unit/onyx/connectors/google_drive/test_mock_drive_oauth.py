"""The mock Google Drive server's sign-in flow: Google's authorization
endpoint, the code grant with PKCE, and refresh grants that a test revokes,
expires or rotates. The personal index end-to-end tests sign in through it."""

import base64
import hashlib
import secrets
from collections.abc import Iterator
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from tests.integration.mock_services.mock_google_drive_server.mock_gdrive.app import (
    app,
)

_SCOPE = "https://www.googleapis.com/auth/"
_DRIVE_FILE = _SCOPE + "drive.file"
_DRIVE_READONLY = _SCOPE + "drive.readonly"
_CLIENT_ID = "mock-drive-client.apps.googleusercontent.com"
_CLIENT_SECRET = "mock-drive-client-secret"
_REDIRECT_URI = "https://onyx.example.test/mcp/oauth/callback"
_USER = "user1@onyx-mock.test"


@pytest.fixture
def mock() -> Iterator[TestClient]:
    with TestClient(app) as client:
        client.post(
            "/_mock/corpus",
            json={"num_users": 2, "num_shared_drives": 0, "files_per_user": 3},
        ).raise_for_status()
        client.patch(
            "/_mock/config",
            json={
                "latency": {"enabled": False},
                "oauth": {"rotate_refresh_tokens": False},
            },
        ).raise_for_status()
        yield client


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(32)
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).decode().rstrip("=")


def _authorize(
    mock: TestClient,
    challenge: str,
    scopes: list[str],
    **consent: str,
) -> dict[str, list[str]]:
    response = mock.get(
        "/o/oauth2/v2/auth",
        params={
            "client_id": _CLIENT_ID,
            "redirect_uri": _REDIRECT_URI,
            "response_type": "code",
            "scope": " ".join(scopes),
            "state": "s1",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "access_type": "offline",
            "mock_email": _USER,
            **consent,
        },
        follow_redirects=False,
    )
    assert response.status_code == 302, response.text
    location = response.headers["location"]
    assert location.startswith(_REDIRECT_URI)
    return parse_qs(urlparse(location).query)


def _token(mock: TestClient, **form: str) -> Any:
    return mock.post(
        "/token",
        data={"client_id": _CLIENT_ID, "client_secret": _CLIENT_SECRET, **form},
    )


def _sign_in(mock: TestClient, scopes: list[str], **consent: str) -> dict[str, Any]:
    verifier, challenge = _pkce()
    query = _authorize(mock, challenge, scopes, **consent)
    response = _token(
        mock,
        grant_type="authorization_code",
        code=query["code"][0],
        redirect_uri=_REDIRECT_URI,
        code_verifier=verifier,
    )
    assert response.status_code == 200, response.text
    return response.json()


def _drive_status(mock: TestClient, access_token: str) -> int:
    return mock.get(
        "/drive/v3/files", headers={"authorization": f"Bearer {access_token}"}
    ).status_code


def test_code_grant_gives_working_tokens(mock: TestClient) -> None:
    tokens = _sign_in(mock, [_DRIVE_FILE, _DRIVE_READONLY])
    assert tokens["scope"].split() == [_DRIVE_FILE, _DRIVE_READONLY]
    assert _drive_status(mock, tokens["access_token"]) == 200

    refreshed = _token(
        mock, grant_type="refresh_token", refresh_token=tokens["refresh_token"]
    )
    assert refreshed.status_code == 200
    assert _drive_status(mock, refreshed.json()["access_token"]) == 200


def test_code_is_single_use_and_checks_pkce_and_redirect(mock: TestClient) -> None:
    verifier, challenge = _pkce()
    code = _authorize(mock, challenge, [_DRIVE_READONLY])["code"][0]
    wrong = _token(
        mock,
        grant_type="authorization_code",
        code=code,
        redirect_uri=_REDIRECT_URI,
        code_verifier="not-the-verifier",
    )
    assert wrong.status_code == 400
    # The failed exchange used the code up.
    again = _token(
        mock,
        grant_type="authorization_code",
        code=code,
        redirect_uri=_REDIRECT_URI,
        code_verifier=verifier,
    )
    assert again.json()["error"] == "invalid_grant"

    verifier, challenge = _pkce()
    code = _authorize(mock, challenge, [_DRIVE_READONLY])["code"][0]
    other_redirect = _token(
        mock,
        grant_type="authorization_code",
        code=code,
        redirect_uri="https://elsewhere.test/callback",
        code_verifier=verifier,
    )
    assert other_redirect.json()["error"] == "redirect_uri_mismatch"


def test_client_secret_is_checked(mock: TestClient) -> None:
    verifier, challenge = _pkce()
    code = _authorize(mock, challenge, [_DRIVE_READONLY])["code"][0]
    response = mock.post(
        "/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": _REDIRECT_URI,
            "code_verifier": verifier,
        },
        auth=(_CLIENT_ID, "wrong"),
    )
    assert response.status_code == 401


def test_consent_choices(mock: TestClient) -> None:
    _, challenge = _pkce()
    denied = _authorize(mock, challenge, [_DRIVE_READONLY], mock_deny="access_denied")
    assert denied == {"error": ["access_denied"], "state": ["s1"]}

    partial = _sign_in(mock, [_DRIVE_FILE, _DRIVE_READONLY], mock_grant=_DRIVE_FILE)
    assert partial["scope"].split() == [_DRIVE_FILE]

    # Incremental authorization keeps what the account granted before.
    added = _sign_in(mock, [_DRIVE_READONLY], include_granted_scopes="true")
    assert set(added["scope"].split()) == {_DRIVE_FILE, _DRIVE_READONLY}


def test_revoke_ends_access_and_refresh(mock: TestClient) -> None:
    tokens = _sign_in(mock, [_DRIVE_READONLY])
    mock.post("/_mock/oauth/revoke", json={"email": _USER}).raise_for_status()

    assert _drive_status(mock, tokens["access_token"]) == 401
    refreshed = _token(
        mock, grant_type="refresh_token", refresh_token=tokens["refresh_token"]
    )
    assert refreshed.json()["error"] == "invalid_grant"
    stats = mock.get("/_mock/oauth/stats").json()["accounts"][_USER]
    assert stats["refresh_failures"] == 1


def test_expire_ends_access_but_not_refresh(mock: TestClient) -> None:
    tokens = _sign_in(mock, [_DRIVE_READONLY])
    mock.post("/_mock/oauth/expire", json={"email": _USER}).raise_for_status()

    assert _drive_status(mock, tokens["access_token"]) == 401
    refreshed = _token(
        mock, grant_type="refresh_token", refresh_token=tokens["refresh_token"]
    )
    assert _drive_status(mock, refreshed.json()["access_token"]) == 200


def test_rotation_ends_the_old_refresh_token(mock: TestClient) -> None:
    mock.patch(
        "/_mock/config", json={"oauth": {"rotate_refresh_tokens": True}}
    ).raise_for_status()
    tokens = _sign_in(mock, [_DRIVE_READONLY])
    first = _token(
        mock, grant_type="refresh_token", refresh_token=tokens["refresh_token"]
    ).json()
    assert first["refresh_token"] != tokens["refresh_token"]

    reuse = _token(
        mock, grant_type="refresh_token", refresh_token=tokens["refresh_token"]
    )
    assert reuse.json()["error"] == "invalid_grant"
    stats = mock.get("/_mock/oauth/stats").json()["accounts"][_USER]
    assert stats["rotated_token_reuses"] == 1
    assert stats["refreshes"] == 1


def test_token_faults_and_lifetime(mock: TestClient) -> None:
    mock.patch(
        "/_mock/config", json={"oauth": {"access_token_lifetime_s": 60}}
    ).raise_for_status()
    tokens = _sign_in(mock, [_DRIVE_READONLY])
    assert tokens["expires_in"] == 60

    mock.post("/_mock/oauth/token-faults", json={"count": 1}).raise_for_status()
    failed = _token(
        mock, grant_type="refresh_token", refresh_token=tokens["refresh_token"]
    )
    assert failed.status_code == 503
    ok = _token(mock, grant_type="refresh_token", refresh_token=tokens["refresh_token"])
    assert ok.status_code == 200


def test_mcp_endpoint_lists_its_tool_for_a_valid_token(mock: TestClient) -> None:
    assert (
        mock.post(
            "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        ).status_code
        == 401
    )

    tokens = _sign_in(mock, [_DRIVE_READONLY])
    headers = {"authorization": f"Bearer {tokens['access_token']}"}
    initialize = mock.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        headers=headers,
    ).json()
    assert initialize["result"]["capabilities"] == {"tools": {"listChanged": False}}
    tools = mock.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        headers=headers,
    ).json()
    assert [tool["name"] for tool in tools["result"]["tools"]] == ["whoami"]
    call = mock.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "whoami", "arguments": {}},
        },
        headers=headers,
    ).json()
    assert call["result"]["content"][0]["text"] == _USER


def test_mcp_discovery_documents_name_the_forwarded_base(mock: TestClient) -> None:
    """A product server answers 401 with its resource metadata, which names
    the mock as the authorization server, at the base a forwarder sends."""
    base = "https://127.0.0.1:9443"
    headers = {"x-forwarded-base": base}
    unauthorized = mock.post("/mcp/drive", json={}, headers=headers)
    assert unauthorized.status_code == 401
    challenge = unauthorized.headers["www-authenticate"]
    metadata_url = f"{base}/.well-known/oauth-protected-resource/mcp/drive"
    assert f'resource_metadata="{metadata_url}"' in challenge

    resource = mock.get(
        "/.well-known/oauth-protected-resource/mcp/drive", headers=headers
    ).json()
    assert resource["resource"] == f"{base}/mcp/drive"
    assert resource["authorization_servers"] == [base]

    server = mock.get("/.well-known/oauth-authorization-server", headers=headers)
    assert server.json()["issuer"] == base
    assert server.json()["token_endpoint"] == f"{base}/token"
