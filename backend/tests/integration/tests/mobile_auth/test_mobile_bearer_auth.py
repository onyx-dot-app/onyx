"""Integration tests for the mobile bearer-token auth gateway (PR 1).

Verifies that a native client can obtain / use / refresh / revoke the existing
session token as a Bearer (Authorization header) instead of the web cookie,
and that the web cookie flow is unaffected.
"""

import httpx2

from onyx.configs.constants import FASTAPI_USERS_AUTH_COOKIE_NAME
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.test_models import DATestUser
from tests.integration.tests.mobile_auth._helpers import (
    assert_mobile_session_lifecycle,
    mobile_login,
)


def test_mobile_bearer_login_refresh_logout(admin_user: DATestUser) -> None:
    assert_mobile_session_lifecycle(admin_user)


def test_mobile_bearer_login_bad_credentials(admin_user: DATestUser) -> None:
    resp = mobile_login(admin_user.email, "definitely-not-the-password")
    # fastapi-users returns 400 LOGIN_BAD_CREDENTIALS; accept 401 defensively.
    assert resp.status_code in (400, 401)
    assert "access_token" not in resp.json()


def test_web_cookie_login_still_works(admin_user: DATestUser) -> None:
    # Regression guard: adding the mobile bearer backend must not disturb the
    # existing web cookie login.
    headers = admin_user.headers.copy()
    headers.pop("Content-Type", None)
    resp = client.post(
        url=f"{API_SERVER_URL}/auth/login",
        data={"username": admin_user.email, "password": admin_user.password},
        headers=headers,
    )
    resp.raise_for_status()
    assert resp.cookies.get(FASTAPI_USERS_AUTH_COOKIE_NAME)
    client.cookies.clear()


def test_mobile_refresh_rejects_web_cookie(admin_user: DATestUser) -> None:
    # A same-origin script holds only the HttpOnly cookie. The bearer refresh
    # must not turn that cookie into a token in a readable JSON body.
    client.cookies.clear()
    resp: httpx2.Response = client.post(
        url=f"{API_SERVER_URL}/auth/mobile/refresh", headers=admin_user.headers
    )
    assert resp.status_code in (401, 403), resp.text
    assert "access_token" not in resp.text


def test_web_cookie_refresh_still_works(admin_user: DATestUser) -> None:
    client.cookies.clear()
    resp: httpx2.Response = client.post(
        url=f"{API_SERVER_URL}/auth/refresh", headers=admin_user.headers
    )
    resp.raise_for_status()
    assert "access_token" not in resp.text
    client.cookies.clear()
