"""The catalog routes over HTTP against a live stack: the catalog for members
and admins, and an admin's catalog integration with products. The MCP
servers are the mock vendor in tests/integration/mock_services."""

import socket
import subprocess
import sys
import time
from collections.abc import Generator
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.test_models import DATestUser

MOCK_VENDOR_SCRIPT = (
    Path(__file__).resolve().parents[2]
    / "mock_services"
    / "mcp_test_server"
    / "run_mock_mcp_vendor.py"
)
GOOGLE = "google_workspace"


@pytest.fixture(scope="module")
def vendor() -> Generator[str, None, None]:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    process = subprocess.Popen([sys.executable, str(MOCK_VENDOR_SCRIPT), str(port)])
    base_url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 20
        while True:
            try:
                if httpx.get(f"{base_url}/healthz", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            if process.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError("The mock MCP vendor did not start")
            time.sleep(0.1)  # test-flakes: allow the mock sends no start event
        yield base_url
    finally:
        process.terminate()
        process.wait(timeout=10)


@pytest.fixture
def loopback_allowed(admin_user: DATestUser) -> Generator[None, None, None]:
    """SSRF Protection at Disabled, which the mock vendor on loopback needs."""
    settings = client.get(
        f"{API_SERVER_URL}/admin/security",
        headers=admin_user.headers,
        cookies=admin_user.cookies,
    )
    settings.raise_for_status()
    before = settings.json()["ssrf_protection_level"]
    _put_ssrf_level(admin_user, "disabled")
    try:
        yield
    finally:
        _put_ssrf_level(admin_user, before)


def _put_ssrf_level(admin_user: DATestUser, level: str) -> None:
    client.put(
        f"{API_SERVER_URL}/admin/security",
        json={"ssrf_protection_level": level},
        headers=admin_user.headers,
        cookies=admin_user.cookies,
    ).raise_for_status()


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


def _google(vendor: str, **enabled: bool) -> dict[str, Any]:
    return {
        "name": "Google Workspace",
        "auth_mode": "individual",
        "auth_method": "oauth2",
        "oauth_client": {
            "provider_mode": "discovery",
            "client_id": "mock-vendor-client",
            "client_secret": "mock-vendor-secret",
        },
        "config": {
            "shape": "mcp_server",
            "catalog_key": GOOGLE,
            "products": [
                {
                    "key": "gmail",
                    "url": f"{vendor}/mail/mcp",
                    "enabled": enabled.get("gmail", True),
                },
                {
                    "key": "drive",
                    "url": f"{vendor}/files/mcp",
                    "enabled": enabled.get("drive", True),
                },
                *(
                    {"key": key, "enabled": False}
                    for key in ("docs", "sheets", "slides", "calendar", "tasks", "chat")
                ),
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
    body = _google("https://mcp.example.com")
    body["config"]["server_url"] = "https://mcp.example.com/mcp"
    assert _call(admin_user, "POST", "/admin/integrations", body).status_code in (
        400,
        422,
    )


def test_an_admin_turns_products_on_and_off(
    admin_user: DATestUser,
    vendor: str,
    created: list[int],
    loopback_allowed: None,  # noqa: ARG001
) -> None:
    response = _call(
        admin_user,
        "POST",
        "/admin/integrations",
        _google(vendor, gmail=False, drive=False),
    )
    response.raise_for_status()
    integration_id = response.json()["id"]
    created.append(integration_id)
    assert [p["enabled"] for p in response.json()["config"]["products"]][:2] == [
        False,
        False,
    ]

    # The admin has no connection: Gmail's server lists its tools with no
    # sign-in, and Drive's does not.
    response = _call(
        admin_user,
        "PATCH",
        f"/admin/integrations/{integration_id}",
        {
            "config": {
                "shape": "mcp_server",
                "catalog_key": GOOGLE,
                "products": [
                    {"key": "gmail", "url": f"{vendor}/mail/mcp"},
                    {"key": "drive", "url": f"{vendor}/files/mcp"},
                ],
            }
        },
    )
    response.raise_for_status()
    products = {p["key"]: p for p in response.json()["config"]["products"]}
    assert (products["gmail"]["enabled"], products["gmail"]["reason"]) == (True, None)
    assert products["drive"]["reason"] == "tools_not_loaded"
    actions = _call(
        admin_user, "GET", f"/admin/integrations/{integration_id}/actions"
    ).json()["actions"]
    assert "gmail__whoami" in {action["key"] for action in actions}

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
    actions = _call(
        admin_user, "GET", f"/admin/integrations/{integration_id}/actions"
    ).json()["actions"]
    assert not any(action["key"].startswith("gmail__") for action in actions)
