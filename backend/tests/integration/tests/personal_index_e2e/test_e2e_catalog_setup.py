"""S45: an admin sets Google Drive up from the integration catalog's Google
Workspace entry, through the real admin routes, then a user connects a
Drive template on it and searches.

A catalog entry takes only the client ID and secret (the discovery mode):
Google's MCP servers publish the OAuth endpoints, and the admin has no field
for a URL. So the test points only the entry's URLs at the mock, in the
test process: each product's MCP server URL and the authorization server go
to an https forwarder in front of the mock, which publishes the discovery
documents as Google does. The test blocks and records each lookup of a
Google host, and asserts that there was none."""

import os
import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import pytest

from onyx.integrations import integration_catalog
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.mock_llm import MockLLMScript
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.personal_index_e2e import (
    ALICE_DRIVE,
    DRIVE,
    DRIVE_READONLY,
    MOCK_CLIENT_ID,
    MOCK_CLIENT_SECRET,
    MockDrive,
    create_drive_template,
    member_template,
    pair_files,
    search,
    sign_in,
    start_connect,
    wait_for_index,
    wait_for_metadata_sync,
)
from tests.integration.common_utils.test_models import DATestUser
from tests.integration.common_utils.tls_forwarder import (
    tls_forwarder,
    trust_forwarder,
)

pytestmark = [
    pytest.mark.skipif(
        os.environ.get("RUN_EE_TESTS", "").lower() != "true",
        reason="The personal index is enterprise only",
    ),
    pytest.mark.usefixtures("loopback_oauth"),
]

_CATALOG_KEY = "google_workspace"
_GOOGLE_HOSTS = ("google.com", "googleapis.com")


@pytest.fixture
def google_lookups(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Refuses each DNS lookup of a Google host in the test process (the
    API runs here) and records it."""
    lookups: list[str] = []
    real = socket.getaddrinfo

    def guarded(host: Any, *args: Any, **kwargs: Any) -> Any:
        name = host.decode() if isinstance(host, bytes) else str(host)
        if any(name == h or name.endswith(f".{h}") for h in _GOOGLE_HOSTS):
            lookups.append(name)
            raise socket.gaierror(socket.EAI_NONAME, f"{name} is blocked in tests")
        return real(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", guarded)
    yield lookups


def _point_catalog_at(monkeypatch: pytest.MonkeyPatch, base: str) -> None:
    """The Google Workspace entry with its URLs at ``base``; nothing else
    changes."""
    entry = integration_catalog.CATALOG[_CATALOG_KEY]
    patched = entry.model_copy(
        update={
            "authorization_server": base,
            "products": tuple(
                product.model_copy(
                    update={"url": f"{base}/mcp/{product.key}", "former_urls": ()}
                )
                for product in entry.products
            ),
        }
    )
    monkeypatch.setitem(integration_catalog.CATALOG, _CATALOG_KEY, patched)
    for key, match in integration_catalog.products_by_url([patched]).items():
        monkeypatch.setitem(integration_catalog.PRODUCTS_BY_URL, key, match)


def test_catalog_google_workspace_setup(
    admin_user: DATestUser,
    drive: MockDrive,
    mock_llm: MockLLMScript,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    google_lookups: list[str],
) -> None:
    """S45."""
    with tls_forwarder(drive.url, tmp_path) as (https_url, cert_path, forwarded):
        trust_forwarder(monkeypatch, cert_path, tmp_path)
        _point_catalog_at(monkeypatch, https_url)
        created = client.post(
            f"{API_SERVER_URL}/admin/integrations",
            json={
                "name": f"Google Workspace {uuid4().hex[:6]}",
                "state": "available",
                "auth_mode": "individual",
                "auth_method": "oauth2",
                "oauth_client": {
                    "provider_mode": "discovery",
                    "client_id": MOCK_CLIENT_ID,
                    "client_secret": MOCK_CLIENT_SECRET,
                },
                "config": {"shape": "mcp_server", "catalog_key": _CATALOG_KEY},
            },
            headers=admin_user.headers,
        )
        assert created.status_code == 200, created.text
        detail = created.json()
        assert detail["config"]["catalog_key"] == _CATALOG_KEY
        integration_id = int(detail["id"])

        template_id = create_drive_template(admin_user, integration_id)
        alice = UserManager.create(name=f"pi_e2e_alice_{uuid4().hex[:6]}")
        attempt = start_connect(alice, template_id)
        assert attempt.state == "sign_in_required", attempt
        assert attempt.authorization_url is not None
        query = parse_qs(urlparse(attempt.authorization_url).query)
        requested = set(query["scope"][0].split())
        # The index needs drive.readonly; the catalog's Drive product asks
        # for drive. The index sign-in asks for both.
        assert {DRIVE, DRIVE_READONLY} <= requested, requested

        signed_in = sign_in(alice, drive, attempt.authorization_url, ALICE_DRIVE)
        assert signed_in.status_code == 200, signed_in.text
        pair_id = member_template(alice, template_id)["cc_pair_id"]
        assert pair_id is not None
        wait_for_index(pair_id, admin_user)
        wait_for_metadata_sync(pair_id)

        # The API (served in this process through TestClient) used the
        # patched entry: discovery and the code exchange came through the
        # forwarder, which only the patched URLs name.
        assert any(
            path.startswith("GET /.well-known/oauth-protected-resource/mcp/")
            for path in forwarded
        ), forwarded
        assert "POST /token" in forwarded, forwarded
        files = pair_files(pair_id)
        assert set(files) == drive.visible_files(ALICE_DRIVE)
        file_id = min(files)
        result = search(mock_llm, alice, drive.file_name(file_id))
        assert files[file_id] in result.document_ids
    assert google_lookups == []
