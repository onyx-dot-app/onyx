"""Basic grants create:integrations and create:plugins. A basic user changes
only its own private integration, through member routes, never /admin."""

import io
import json
import os
import zipfile
from uuid import uuid4

import pytest

from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.integration import IntegrationManager
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.managers.user_group import UserGroupManager
from tests.integration.common_utils.test_models import DATestUser
from tests.integration.tests.integrations.test_integrations_api import _openapi_body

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
    created = client.post(URL, json=_openapi_body(), headers=h)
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
