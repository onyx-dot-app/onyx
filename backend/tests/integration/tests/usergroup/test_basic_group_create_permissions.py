"""Basic grants create:integrations and create:plugins. A basic user changes
only its own private integration, through member routes, never /admin."""

import io
import json
import os
import zipfile
from collections.abc import Generator
from typing import Any
from uuid import uuid4

import pytest

from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.integration import IntegrationManager
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.managers.user_group import UserGroupManager
from tests.integration.common_utils.test_models import DATestUser
from tests.integration.tests.integrations.test_integrations_api import (
    OPENAPI_SPEC,
    _openapi_body,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_EE_TESTS", "").lower() != "true", reason="EE only"
)
URL = f"{API_SERVER_URL}/integrations"


def _plugin_zip() -> bytes:
    name, buffer = f"kit-{uuid4().hex[:6]}", io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr(".claude-plugin/plugin.json", json.dumps({"name": name}))
        zf.writestr(
            f"skills/{name}/SKILL.md", f"---\nname: {name}\ndescription: D\n---\n\nI\n"
        )
    return buffer.getvalue()


@pytest.mark.parametrize("token_on", [True, False])
def test_create_tokens(new_admin_user: DATestUser, token_on: bool) -> None:
    admin = new_admin_user
    basic = UserGroupManager.get_default(user_performing_action=admin, name="Basic")
    granted = set(UserGroupManager.get_permissions_by_id(basic.id, admin))
    assert {"create:integrations", "create:plugins"} <= granted
    if not token_on:
        UserGroupManager.set_permissions_by_id(basic.id, [], admin).raise_for_status()
    h = UserManager.create(name=f"creator-{uuid4().hex[:6]}").headers
    expected = 200 if token_on else 403
    upload = client.post(
        f"{API_SERVER_URL}/plugins/upload",
        files={"bundle": ("p.zip", _plugin_zip())},
        headers={k: v for k, v in h.items() if k != "Content-Type"},
    )
    assert upload.status_code == expected, upload.text
    market = {"repository": "a/b", "scope": "personal"}
    refused = client.post(f"{API_SERVER_URL}/marketplaces", json=market, headers=h)
    assert ("permission to add plugins" in refused.text) is not token_on

    spec = {"openapi_document": _openapi_body()["config"]["openapi_document"]}
    imported = client.post(f"{URL}/openapi", json=spec, headers=h)
    assert imported.status_code == expected
    own_body = _openapi_body(auth_mode="individual")
    created = client.post(URL, json=own_body, headers=h)
    assert created.status_code == expected, created.text
    admin_create = client.post(f"{API_SERVER_URL}/admin/integrations", headers=h)
    assert admin_create.status_code == 403
    if not token_on:
        return
    own = f"{URL}/{created.json()['id']}"
    renamed = client.patch(own, json={"name": "Renamed"}, headers=h)
    assert renamed.json()["name"] == "Renamed"
    other = IntegrationManager.create(_openapi_body(), admin)
    assert client.delete(f"{URL}/{other.id}", headers=h).status_code in (403, 404)
    assert client.delete(own, headers=h).status_code == 204


def _spec_body(server_url: str) -> dict[str, Any]:
    body = _openapi_body(auth_mode="individual")
    spec = {**OPENAPI_SPEC, "servers": [{"url": server_url}]}
    body["config"] = {"shape": "openapi", "openapi_document": json.dumps(spec)}
    return body


@pytest.fixture
def validate_all(new_admin_user: DATestUser) -> Generator[None, None, None]:
    url = f"{API_SERVER_URL}/admin/security"
    before = client.get(url, headers=new_admin_user.headers).json()
    client.put(
        url,
        json={"ssrf_protection_level": "validate_all"},
        headers=new_admin_user.headers,
    ).raise_for_status()
    yield
    client.put(
        url,
        json={"ssrf_protection_level": before["ssrf_protection_level"]},
        headers=new_admin_user.headers,
    ).raise_for_status()


@pytest.mark.usefixtures("validate_all")
def test_a_member_integration_cannot_reach_the_private_network(
    new_admin_user: DATestUser,
) -> None:
    """Admins may call private hosts (ENG-4421); no admin checked a member's
    URL, so it gets the admin SSRF level."""
    h = UserManager.create(name=f"ssrf-{uuid4().hex[:6]}").headers
    private = _spec_body("http://10.0.0.5")
    refused = client.post(URL, json=private, headers=h)
    assert refused.status_code == 400, refused.text
    assert "not allowed" in refused.text

    own = client.post(URL, json=_spec_body("https://weather.example.com"), headers=h)
    assert own.status_code == 200, own.text
    moved = client.patch(
        f"{URL}/{own.json()['id']}", json={"config": private["config"]}, headers=h
    )
    assert moved.status_code == 400, moved.text

    admin = IntegrationManager.create(private, new_admin_user)
    IntegrationManager.delete(admin.id, new_admin_user)
    client.delete(f"{URL}/{own.json()['id']}", headers=h)


@pytest.mark.usefixtures("new_admin_user")
@pytest.mark.parametrize(
    "organization",
    [
        {"auth_mode": "shared", "auth_method": "oauth2"},
        {"auth_mode": "shared", "auth_method": "api_key"},
        {"organization_fields": {"api_key": "k-1"}},
    ],
)
def test_a_member_integration_cannot_use_organization_credentials(
    organization: dict[str, Any],
) -> None:
    """Organization credentials are set up only in the Admin panel. The
    creator's own key is saved with the add as the creator's connection."""
    creator = UserManager.create(name=f"org-{uuid4().hex[:6]}")
    own_body = _openapi_body(auth_mode="individual")
    refused = client.post(
        URL, json={**own_body, **organization}, headers=creator.headers
    )
    assert refused.status_code == 400, refused.text
    assert "Admin panel" in refused.text

    keyed = client.post(
        URL,
        json={**own_body, "user_fields": {"api_key": "k-1"}},
        headers=creator.headers,
    )
    assert keyed.status_code == 200, keyed.text
    own = keyed.json()["id"]
    (view,) = [i for i in IntegrationManager.list_member(creator) if i.id == own]
    assert view.access.state.value == "connected"
    assert view.auth_mode.value == "individual"
    configuration = client.get(f"{URL}/{own}/configuration", headers=creator.headers)
    assert configuration.status_code == 200, configuration.text
    assert configuration.json()["header_template"] == {"X-Api-Key": "{api_key}"}

    changed = client.patch(
        f"{URL}/{own}",
        json={"auth_mode": "shared", "auth_method": "api_key"},
        headers=creator.headers,
    )
    assert changed.status_code == 400, changed.text
    renamed = client.patch(
        f"{URL}/{own}", json={"name": "Mine"}, headers=creator.headers
    )
    assert renamed.json()["name"] == "Mine"
    assert client.delete(f"{URL}/{own}", headers=creator.headers).status_code == 204


def test_another_users_integration_has_no_member_configuration(
    new_admin_user: DATestUser,
) -> None:
    member = UserManager.create(name=f"cfg-{uuid4().hex[:6]}")
    other = IntegrationManager.create(_openapi_body(), new_admin_user)
    try:
        read = client.get(f"{URL}/{other.id}/configuration", headers=member.headers)
        assert read.status_code == 404, read.text
    finally:
        IntegrationManager.delete(other.id, new_admin_user)


def test_the_member_route_gives_a_manager_its_own_integration(
    new_admin_user: DATestUser,
) -> None:
    created = client.post(
        URL,
        json=_openapi_body(auth_mode="individual"),
        headers=new_admin_user.headers,
    )
    assert created.status_code == 200, created.text
    own = created.json()["id"]
    try:
        listed = IntegrationManager.list_member(new_admin_user)
        assert own in {i.id for i in listed}
    finally:
        IntegrationManager.delete(own, new_admin_user)
