"""The MCP server serves a user's custom skills through the MCP Skills
extension, for the client to run."""

import asyncio
import io
import json
import zipfile
from uuid import uuid4

import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.skills import MCPSkill, Skill, SkillsClientExtension

from onyx.db.enums import Permission
from onyx.skills.bundle import build_skill_md
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.skill import SkillManager
from tests.integration.common_utils.test_models import DATestUser
from tests.integration.tests.mcp.test_mcp_server_search import (
    STREAMABLE_HTTP_URL,
    auth_headers,
)

pytestmark = pytest.mark.usefixtures("onyx_mcp_server")


def _list_and_read(headers: dict[str, str], uri: str) -> tuple[list[MCPSkill], Skill]:
    async def _run() -> tuple[list[MCPSkill], Skill]:
        async with Client(
            StreamableHttpTransport(STREAMABLE_HTTP_URL, headers=headers),
            extensions=[SkillsClientExtension()],
        ) as mcp_client:
            return await mcp_client.list_skills(), await mcp_client.read_skill(uri)

    return asyncio.run(_run())


def test_mcp_serves_a_plugin_skill_for_the_client_to_run(
    admin_user: DATestUser,
) -> None:
    plugin_name = f"kit-{uuid4().hex[:8]}"
    files = {
        "SKILL.md": build_skill_md(
            name="review",
            description="Review a change.",
            instructions_markdown="Read references/style.md first.",
        ).encode(),
        "references/style.md": f"Short sentences {uuid4().hex}.".encode(),
        "assets/logo.bin": bytes(range(256)),
    }
    bundle = io.BytesIO()
    with zipfile.ZipFile(bundle, "w") as bundle_zip:
        bundle_zip.writestr(
            ".claude-plugin/plugin.json", json.dumps({"name": plugin_name})
        )
        for path, content in files.items():
            bundle_zip.writestr(f"skills/review/{path}", content)
    SkillManager.upload_plugin(admin_user, bundle.getvalue())
    headers = auth_headers(admin_user, "mcp-skills-extension", [Permission.READ_CHAT])
    uri = f"skill://{plugin_name}/review/SKILL.md"

    skills, skill = _list_and_read(headers, uri)

    assert uri in {entry.uri for entry in skills}
    assert [entry.uri for entry in skills if entry.uri.startswith("skill://onyx/")] == [
        "skill://onyx/use-onyx/SKILL.md"
    ]
    assert dict(skill.files) == files


def test_the_files_route_refuses_a_built_in(admin_user: DATestUser) -> None:
    response = client.get(
        f"{API_SERVER_URL}/plugins/chat-skills/files",
        params={"name": "onyx:pptx"},
        headers=admin_user.headers,
    )

    assert response.status_code == 404, response.text
