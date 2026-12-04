"""Integration tests for backend-owned locale cookie reconciliation.

The backend owns the NEXT_LOCALE cookie the web server layout reads:
- PATCH /user/language sets it alongside the DB update
- GET /me sets it when the request cookie disagrees with the effective language
- a user without a stored preference follows Settings.default_language
"""

import httpx2

from onyx.configs.constants import NEXT_LOCALE_COOKIE_NAME
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.test_models import DATestUser


def _locale_cookie(response: httpx2.Response) -> str | None:
    return response.cookies.get(NEXT_LOCALE_COOKIE_NAME)


def _headers_with_locale_cookie(user: DATestUser, locale: str) -> dict[str, str]:
    # user.headers carries the auth cookie in an explicit Cookie header, and
    # the client's cookie jar is skipped when a request already has one — the
    # locale cookie must be appended to the header itself.
    return {
        **user.headers,
        "Cookie": f"{user.headers['Cookie']}; {NEXT_LOCALE_COOKIE_NAME}={locale}",
    }


def patch_settings(admin_user: DATestUser, **settings: str | bool) -> None:
    client.patch(
        url=f"{API_SERVER_URL}/admin/settings",
        json=settings,
        headers=admin_user.headers,
    ).raise_for_status()


def test_language_patch_sets_locale_cookie(reset: None) -> None:  # noqa: ARG001
    user: DATestUser = UserManager.create()

    response = client.patch(
        url=f"{API_SERVER_URL}/user/language",
        json={"language": "es"},
        headers=user.headers,
    )
    response.raise_for_status()
    assert _locale_cookie(response) == "es"

    # The stored preference now reads back as Spanish.
    me = client.get(url=f"{API_SERVER_URL}/me", headers=user.headers)
    me.raise_for_status()
    assert me.json()["preferences"]["language"] == "es"


def test_me_reconciles_stale_locale_cookie(reset: None) -> None:  # noqa: ARG001
    user: DATestUser = UserManager.create()

    client.patch(
        url=f"{API_SERVER_URL}/user/language",
        json={"language": "de"},
        headers=user.headers,
    ).raise_for_status()

    # A request without a locale cookie gets one set from the preference.
    missing = client.get(url=f"{API_SERVER_URL}/me", headers=user.headers)
    missing.raise_for_status()
    assert _locale_cookie(missing) == "de"

    # A request carrying a stale locale cookie gets it reconciled.
    stale = client.get(
        url=f"{API_SERVER_URL}/me",
        headers=_headers_with_locale_cookie(user, "fr"),
    )
    stale.raise_for_status()
    assert _locale_cookie(stale) == "de"

    # A request already carrying the right cookie is left alone.
    current = client.get(
        url=f"{API_SERVER_URL}/me",
        headers=_headers_with_locale_cookie(user, "de"),
    )
    current.raise_for_status()
    assert _locale_cookie(current) is None


def test_workspace_default_applies_until_user_chooses(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
) -> None:
    patch_settings(admin_user, default_language="fr", anonymous_user_enabled=True)
    try:
        # An anonymous visitor whose browser still carries a signed-out
        # user's cookie is moved to the workspace default.
        anonymous = client.get(
            url=f"{API_SERVER_URL}/me",
            headers={"Cookie": f"{NEXT_LOCALE_COOKIE_NAME}=ja"},
        )
        anonymous.raise_for_status()
        assert anonymous.json()["is_anonymous_user"] is True
        assert _locale_cookie(anonymous) == "fr"

        # A user with no language of their own follows the workspace default.
        user: DATestUser = UserManager.create()
        me = client.get(url=f"{API_SERVER_URL}/me", headers=user.headers)
        me.raise_for_status()
        assert _locale_cookie(me) == "fr"
        assert me.json()["preferences"]["language"] is None

        # Their own choice wins over the workspace default.
        chosen = client.patch(
            url=f"{API_SERVER_URL}/user/language",
            json={"language": "es"},
            headers=user.headers,
        )
        chosen.raise_for_status()
        assert _locale_cookie(chosen) == "es"

        # Clearing the choice returns them to the workspace default.
        cleared = client.patch(
            url=f"{API_SERVER_URL}/user/language",
            json={"language": None},
            headers=user.headers,
        )
        cleared.raise_for_status()
        assert _locale_cookie(cleared) == "fr"
        me = client.get(url=f"{API_SERVER_URL}/me", headers=user.headers)
        me.raise_for_status()
        assert me.json()["preferences"]["language"] is None
    finally:
        # The settings record is cached outside the database the reset fixture
        # rebuilds, so later tests would otherwise inherit these values.
        patch_settings(admin_user, default_language="en", anonymous_user_enabled=False)


def test_auth_type_returns_workspace_language_without_session(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
) -> None:
    patch_settings(admin_user, default_language="de")
    try:
        # An explicit empty Cookie header keeps the client's jar, and any
        # session in it, off these requests.
        signed_out = {"Cookie": ""}
        settings = client.get(url=f"{API_SERVER_URL}/settings", headers=signed_out)
        assert settings.status_code == 403

        auth_type = client.get(url=f"{API_SERVER_URL}/auth/type", headers=signed_out)
        auth_type.raise_for_status()
        assert auth_type.json()["default_language"] == "de"
    finally:
        patch_settings(admin_user, default_language="en")
