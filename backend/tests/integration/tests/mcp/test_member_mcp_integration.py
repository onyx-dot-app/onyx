import os
from collections.abc import Generator
from uuid import uuid4

import pytest

from onyx.db.enums import MCPTransport
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.test_models import DATestUser
from tests.integration.tests.mcp.conftest import (
    NO_AUTH_MCP_SERVER_HOST,
    NO_AUTH_MCP_SERVER_SCRIPT,
    serve_mock_mcp_server,
)

API_KEY = "member-key-123"
API_KEY_MCP_SERVER_PORT = int(os.getenv("MOCK_API_KEY_MCP_SERVER_PORT", "8012"))
API_KEY_MCP_SERVER_URL = (
    f"http://{NO_AUTH_MCP_SERVER_HOST}:{API_KEY_MCP_SERVER_PORT}/mcp"
)


@pytest.fixture
def api_key_mcp_server() -> Generator[None, None, None]:
    yield from serve_mock_mcp_server(
        NO_AUTH_MCP_SERVER_SCRIPT.with_name("run_mcp_server_api_key.py"),
        API_KEY_MCP_SERVER_PORT,
        API_KEY,
    )


def test_a_member_mcp_integration_with_a_key_has_its_actions_after_add(
    api_key_mcp_server: None,  # noqa: ARG001
    admin_user: DATestUser,  # noqa: ARG001
) -> None:
    """A member's own integration gets no connection test after Add, so the
    add loads its tools with the member's own key, saved in the same
    request as the member's connection."""
    member = UserManager.create(name=f"own-mcp-{uuid4().hex[:6]}")
    created = client.post(
        f"{API_SERVER_URL}/integrations",
        json={
            "name": f"own-mcp-{uuid4().hex[:8]}",
            "auth_mode": "individual",
            "auth_method": "api_key",
            "header_template": {"Authorization": "Bearer {api_key}"},
            "user_fields": {"api_key": API_KEY},
            "config": {
                "shape": "mcp_server",
                "server_url": API_KEY_MCP_SERVER_URL,
                "transport": MCPTransport.STREAMABLE_HTTP.value,
            },
        },
        headers=member.headers,
        cookies=member.cookies,
    )
    assert created.status_code == 200, created.text
    integration_id = created.json()["id"]
    try:
        grants = client.get(
            f"{API_SERVER_URL}/action-policies/integration/{integration_id}",
            headers=member.headers,
            cookies=member.cookies,
        )
        grants.raise_for_status()
        assert "tool_0" in {action["key"] for action in grants.json()["actions"]}
    finally:
        client.delete(
            f"{API_SERVER_URL}/integrations/{integration_id}",
            headers=member.headers,
            cookies=member.cookies,
        ).raise_for_status()
