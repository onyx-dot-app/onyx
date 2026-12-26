"""Shared helpers for the mobile-auth integration tests."""

import httpx2

from onyx.configs.constants import FASTAPI_USERS_AUTH_COOKIE_NAME
from tests.integration.common_utils.constants import API_SERVER_URL, GENERAL_HEADERS
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.test_models import DATestUser


def mobile_login(email: str, password: str) -> httpx2.Response:
    headers = GENERAL_HEADERS.copy()
    headers.pop("Content-Type", None)
    return client.post(
        url=f"{API_SERVER_URL}/auth/mobile/login",
        data={"username": email, "password": password},
        headers=headers,
    )


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def assert_mobile_session_lifecycle(admin_user: DATestUser) -> None:
    # 1) Mobile login returns a Bearer token as JSON — and must NOT set the web
    #    auth cookie (a native client can't use HttpOnly cookies).
    resp = mobile_login(admin_user.email, admin_user.password)
    resp.raise_for_status()
    body = resp.json()
    assert body["token_type"].lower() == "bearer"
    token = body["access_token"]
    assert token
    assert FASTAPI_USERS_AUTH_COOKIE_NAME not in resp.cookies
    # The shared client jar must not carry a session cookie into later calls;
    # we authenticate purely via the Bearer header.
    client.cookies.clear()

    me = client.get(url=f"{API_SERVER_URL}/me", headers=bearer(token))
    me.raise_for_status()
    assert me.json()["email"] == admin_user.email

    # 3) Refresh returns a usable token (redis/postgres extend the same token;
    #    either way the returned token must authenticate).
    refreshed = client.post(
        url=f"{API_SERVER_URL}/auth/mobile/refresh", headers=bearer(token)
    )
    refreshed.raise_for_status()
    new_token = refreshed.json()["access_token"]
    assert new_token
    client.cookies.clear()
    me2 = client.get(url=f"{API_SERVER_URL}/me", headers=bearer(new_token))
    me2.raise_for_status()
    assert me2.json()["email"] == admin_user.email

    # 4) Logout revokes the token server-side; reuse is rejected.
    logout = client.post(
        url=f"{API_SERVER_URL}/auth/mobile/logout", headers=bearer(new_token)
    )
    logout.raise_for_status()
    client.cookies.clear()
    # The revoked token must no longer authenticate (unauthenticated /me is
    # rejected — 403 in this deployment, 401 in others; both mean "rejected").
    me3 = client.get(url=f"{API_SERVER_URL}/me", headers=bearer(new_token))
    assert me3.status_code in (401, 403)
