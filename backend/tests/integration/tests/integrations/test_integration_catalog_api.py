"""The catalog routes over HTTP against a live stack: the catalog for members
and admins, and an admin's catalog integration with products. A server URL
tells its catalog product, also for a server that an admin adds by URL."""

from collections.abc import Generator
from typing import Any

import httpx
import pytest

from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.test_models import DATestUser

GOOGLE = "google_workspace"


@pytest.fixture
def created(admin_user: DATestUser) -> Generator[list[int], None, None]:
    ids: list[int] = []
    yield ids
    for integration_id in ids:
        client.delete(
            f"{API_SERVER_URL}/admin/integrations/{integration_id}",
            headers=admin_user.headers,
            cookies=admin_user.cookies,
        )


def _call(user: DATestUser, method: str, path: str, body: Any = None) -> httpx.Response:
    return client.request(
        method,
        f"{API_SERVER_URL}{path}",
        json=body,
        headers=user.headers,
        cookies=user.cookies,
    )


def _google(**enabled: bool) -> dict[str, Any]:
    return {
        "name": "Google Workspace",
        "auth_mode": "individual",
        "auth_method": "oauth2",
        "oauth_client": {
            "provider_mode": "discovery",
            "client_id": "test-client",
            "client_secret": "test-secret",
        },
        "config": {
            "shape": "mcp_server",
            "catalog_key": GOOGLE,
            "products": [
                {"key": key, "enabled": enabled.get(key, False)}
                for key in (
                    "gmail",
                    "drive",
                    "docs",
                    "sheets",
                    "slides",
                    "calendar",
                    "tasks",
                    "chat",
                )
            ],
        },
    }


def _entry(views: list[dict[str, Any]], key: str) -> dict[str, Any]:
    return next(view for view in views if view["key"] == key)


def test_members_and_admins_read_the_catalog(
    admin_user: DATestUser, basic_user: DATestUser
) -> None:
    member = _call(basic_user, "GET", "/integrations/catalog")
    member.raise_for_status()
    google = _entry(member.json(), GOOGLE)
    assert google["can_set_up"] is False
    assert "integration_id" not in google and "access" not in google

    admin = _call(admin_user, "GET", "/integrations/catalog")
    admin.raise_for_status()
    google = _entry(admin.json(), GOOGLE)
    assert google["needs_oauth_client"] is True
    assert google["can_set_up"] is True
    assert [product["key"] for product in google["products"]][:2] == ["gmail", "drive"]


def test_a_catalog_key_with_a_server_url_is_refused(admin_user: DATestUser) -> None:
    body = _google(gmail=True)
    body["config"]["server_url"] = "https://mcp.example.com/mcp"
    assert _call(admin_user, "POST", "/admin/integrations", body).status_code in (
        400,
        422,
    )


def test_an_admin_turns_products_on_and_off(
    admin_user: DATestUser, created: list[int]
) -> None:
    response = _call(
        admin_user, "POST", "/admin/integrations", _google(gmail=True, drive=True)
    )
    response.raise_for_status()
    integration_id = response.json()["id"]
    created.append(integration_id)
    assert response.json()["catalog_key"] == GOOGLE
    assert [p["enabled"] for p in response.json()["config"]["products"]][:3] == [
        True,
        True,
        False,
    ]

    response = _call(
        admin_user,
        "PATCH",
        f"/admin/integrations/{integration_id}",
        {
            "config": {
                "shape": "mcp_server",
                "catalog_key": GOOGLE,
                "products": [{"key": "gmail", "enabled": False}],
            }
        },
    )
    response.raise_for_status()
    products = {p["key"]: p for p in response.json()["config"]["products"]}
    assert (products["gmail"]["enabled"], products["drive"]["enabled"]) == (
        False,
        True,
    )


def test_a_server_added_by_url_at_a_catalog_product_is_that_product(
    admin_user: DATestUser, created: list[int]
) -> None:
    catalog = _call(admin_user, "GET", "/integrations/catalog")
    catalog.raise_for_status()
    drive_url = _entry(_entry(catalog.json(), GOOGLE)["products"], "drive")["url"]
    response = _call(
        admin_user,
        "POST",
        "/admin/integrations",
        {
            "name": "Drive",
            "auth_mode": "individual",
            "auth_method": "oauth2",
            "oauth_client": {
                "provider_mode": "discovery",
                "client_id": "test-client",
                "client_secret": "test-secret",
            },
            "config": {"shape": "mcp_server", "server_url": drive_url},
        },
    )
    response.raise_for_status()
    created.append(response.json()["id"])
    assert response.json()["catalog_key"] == GOOGLE
    products = {p["key"]: p["enabled"] for p in response.json()["config"]["products"]}
    assert products["drive"] is True and products["gmail"] is False

    # Products of another catalog entry do not join it.
    response = _call(
        admin_user,
        "PATCH",
        f"/admin/integrations/{response.json()['id']}",
        {"config": {"shape": "mcp_server", "catalog_key": "linear"}},
    )
    assert response.status_code == 400
