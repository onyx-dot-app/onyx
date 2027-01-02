import os
import socket
import subprocess
import sys
import time
from collections.abc import Generator
from pathlib import Path
from uuid import uuid4

import httpx2
import pytest
from pydantic import BaseModel

from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import MCPTransport
from onyx.db.integration import list_mcp_servers
from onyx.tools.tool_name import model_tool_name
from tests.integration.common_utils.constants import (
    API_SERVER_URL,
    MCP_SERVER_HOST,
    MCP_SERVER_PORT,
)
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.test_models import DATestUser

# The client tests do not use the Onyx MCP server, so the mock keeps its own
# port (MOCK_MCP_SERVER_PORT, default 8010) instead of 8090.
NO_AUTH_MCP_SERVER_HOST = os.getenv("TEST_WEB_HOSTNAME", "127.0.0.1")
NO_AUTH_MCP_SERVER_PORT = int(os.getenv("MOCK_MCP_SERVER_PORT", "8010"))
NO_AUTH_MCP_SERVER_URL = (
    f"http://{NO_AUTH_MCP_SERVER_HOST}:{NO_AUTH_MCP_SERVER_PORT}/mcp"
)
BACKEND_DIR = Path(__file__).resolve().parents[4]
NO_AUTH_MCP_SERVER_SCRIPT = (
    Path(__file__).resolve().parents[2]
    / "mock_services"
    / "mcp_test_server"
    / "run_mcp_server_no_auth.py"
)


def release_hold(key: str) -> None:
    """Let the no-auth mock server's `hold` calls for `key` answer."""
    httpx2.post(
        f"http://{NO_AUTH_MCP_SERVER_HOST}:{NO_AUTH_MCP_SERVER_PORT}/release/{key}"
    ).raise_for_status()


# The name that the no-auth mock server gives itself in initialize.
NO_AUTH_SERVER_NAME = "My HTTP MCP"


class ConnectedMCPServer(BaseModel):
    name: str
    integration_id: int
    server_id: int

    def callable_name(self, tool_name: str) -> str:
        """The name the LLM sees for one of the server's tools: the server
        took the name it gives itself in initialize when it was added."""
        return model_tool_name(NO_AUTH_SERVER_NAME, tool_name)


def _serve(
    command: list[str],
    cwd: Path,
    host: str,
    port: int,
    startup_timeout: float,
    env: dict[str, str] | None = None,
) -> Generator[None, None, None]:
    """Run an MCP server process until the generator closes."""
    process = subprocess.Popen(command, cwd=cwd, env=env)
    try:
        deadline = time.monotonic() + startup_timeout
        while True:
            if process.poll() is not None:
                raise RuntimeError(
                    "MCP server process exited unexpectedly during startup"
                )
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.settimeout(0.5)
                if sock.connect_ex((host, port)) == 0:
                    break
            if time.monotonic() > deadline:
                raise TimeoutError(
                    "Timed out waiting for MCP server to accept connections"
                )
            time.sleep(0.1)
        yield
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()


def serve_mock_mcp_server(
    script: Path, port: int, *args: str
) -> Generator[None, None, None]:
    """Run a mock MCP server script on `port` until the generator closes."""
    if not script.exists():
        raise FileNotFoundError(
            f"Expected MCP server script at {script}, but it was not found"
        )
    yield from _serve(
        [sys.executable, str(script), *args, str(port)],
        cwd=script.parent,
        host=NO_AUTH_MCP_SERVER_HOST,
        port=port,
        startup_timeout=10,
    )


@pytest.fixture(scope="module")
def onyx_mcp_server(streaming_api: str) -> Generator[None, None, None]:
    """Run the Onyx MCP server at MCP_SERVER_URL, on top of the test session's
    API server."""
    yield from _serve(
        [sys.executable, "-m", "onyx.mcp_server_main"],
        cwd=BACKEND_DIR,
        host=MCP_SERVER_HOST,
        port=int(MCP_SERVER_PORT),
        startup_timeout=60,
        env={
            **os.environ,
            "MCP_SERVER_ENABLED": "true",
            "API_SERVER_URL_OVERRIDE_FOR_HTTP_REQUESTS": streaming_api,
            # Dev mode ignores the API server override.
            "DEV_MODE": "false",
        },
    )


@pytest.fixture(scope="session")
def mcp_no_auth_server() -> Generator[None, None, None]:
    """Run the no-auth mock MCP server for the session's tests."""
    yield from serve_mock_mcp_server(NO_AUTH_MCP_SERVER_SCRIPT, NO_AUTH_MCP_SERVER_PORT)


@pytest.fixture
def connected_mcp_server(
    mcp_no_auth_server: None,  # noqa: ARG001
    admin_user: DATestUser,
) -> Generator[ConnectedMCPServer, None, None]:
    """A no-auth MCP integration for the organization, with its tools
    discovered at create. Teardown deletes it and its plugin."""
    name = f"integration-mcp-{uuid4().hex[:8]}"
    create_response = client.post(
        f"{API_SERVER_URL}/admin/integrations",
        json={
            "name": name,
            "description": "Integration test MCP server",
            "auth_mode": "none",
            "auth_method": None,
            "config": {
                "shape": "mcp_server",
                "server_url": NO_AUTH_MCP_SERVER_URL,
                "transport": MCPTransport.STREAMABLE_HTTP.value,
            },
        },
        headers=admin_user.headers,
        cookies=admin_user.cookies,
    )
    create_response.raise_for_status()
    detail = create_response.json()
    integration_id = detail["id"]
    try:
        if detail["action_count"] == 0:
            client.post(
                f"{API_SERVER_URL}/admin/integrations/{integration_id}/actions/refresh",
                headers=admin_user.headers,
                cookies=admin_user.cookies,
            ).raise_for_status()
        with get_session_with_current_tenant() as db_session:
            (server,) = list_mcp_servers(integration_id, db_session)
            server_id = server.id
        yield ConnectedMCPServer(
            name=name, integration_id=integration_id, server_id=server_id
        )
    finally:
        client.delete(
            f"{API_SERVER_URL}/admin/integrations/{integration_id}",
            headers=admin_user.headers,
            cookies=admin_user.cookies,
        ).raise_for_status()
