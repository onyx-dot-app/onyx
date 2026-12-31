import logging
from base64 import b64encode
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from fastmcp import Client
from fastmcp.server.auth.auth import AccessToken
from fastmcp.skills import SkillsClientExtension
from mcp.shared.exceptions import MCPError
from mcp.types import TextResourceContents

import onyx.mcp_server.resources.skills as skills_resource_module
import onyx.mcp_server.utils as utils_module
from onyx.mcp_server.api import mcp_server

_TOKEN = AccessToken(token="test-token", client_id="test", scopes=[])
# Served to every caller, whatever the user's own skills are.
_GUIDE_URI = "skill://onyx/use-onyx/SKILL.md"


def _skill_md(name: str, description: str, body: str = "Do the work.") -> bytes:
    return f"---\nname: {name}\ndescription: {description}\n---\n\n{body}\n".encode()


def _entry(name: str, **overrides: Any) -> dict[str, Any]:
    return {
        "name": name,
        "description": f"About {name}",
        "folder": name.replace(":", "--"),
        "version_id": str(uuid4()),
        "path": "",
        **overrides,
    }


@dataclass
class _Stub:
    skills: list[dict[str, Any]]
    files: dict[str, dict[str, bytes]]
    file_errors: dict[str, int] = field(default_factory=dict)
    served_versions: dict[str, str] = field(default_factory=dict)
    chat_access: bool = True
    requests: list[str] = field(default_factory=list)
    params: list[dict[str, str]] = field(default_factory=list)

    @property
    def file_requests(self) -> int:
        return sum(
            path.endswith("/plugins/chat-skills/files") for path in self.requests
        )


@pytest_asyncio.fixture
async def stub(monkeypatch: pytest.MonkeyPatch) -> AsyncGenerator[_Stub, None]:
    state = _Stub(
        skills=[
            _entry("weekly-status"),
            _entry("acme:plan", path="skills/plan"),
            _entry("onyx:pptx", built_in_skill_id="pptx"),
        ],
        files={
            "weekly-status": {
                "SKILL.md": _skill_md("weekly-status", "Write a status update"),
                "references/style.md": b"Short sentences.",
                "scripts/tool.bin": bytes(range(256)),
            },
            # The stored name is the plugin's own, not the served one.
            "acme:plan": {"SKILL.md": _skill_md("planner", "Plan the work")},
        },
    )

    def _handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        state.requests.append(path)
        state.params.append(dict(request.url.params))
        if path.endswith("/plugins/chat-skills"):
            if state.chat_access is False:
                return httpx.Response(
                    403,
                    json={"error_code": "INSUFFICIENT_PERMISSIONS", "detail": "no"},
                )
            return httpx.Response(200, json=state.skills)
        if path.endswith("/plugins/chat-skills/files"):
            name = request.url.params["name"]
            if name in state.file_errors:
                return httpx.Response(state.file_errors[name], json={"detail": "no"})
            files = state.files[name]
            if "path" in request.url.params:
                file_path = request.url.params["path"]
                files = {file_path: files[file_path]}
            version_id = next(
                entry["version_id"] for entry in state.skills if entry["name"] == name
            )
            return httpx.Response(
                200,
                json={
                    "version_id": state.served_versions.get(name, version_id),
                    "files": {
                        path: b64encode(content).decode()
                        for path, content in files.items()
                    },
                },
            )
        return httpx.Response(404, json={"detail": f"unexpected path {path}"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    monkeypatch.setattr(utils_module, "_http_client", client)
    monkeypatch.setattr(skills_resource_module, "require_access_token", lambda: _TOKEN)
    skills_resource_module._manifests.clear()
    yield state
    skills_resource_module._manifests.clear()
    await client.aclose()


def _client() -> Client:
    return Client(mcp_server, extensions=[SkillsClientExtension()])


@pytest.mark.asyncio
@pytest.mark.usefixtures("stub")
async def test_custom_skills_are_listed_and_built_ins_are_not() -> None:
    async with _client() as client:
        skills = await client.list_skills()

    assert {skill.uri: skill.frontmatter.root["name"] for skill in skills} == {
        "skill://acme/plan/SKILL.md": "plan",
        _GUIDE_URI: "use-onyx",
        "skill://weekly-status/SKILL.md": "weekly-status",
    }


@pytest.mark.asyncio
async def test_a_read_skill_has_the_stored_files_and_the_served_name(
    stub: _Stub,
) -> None:
    async with _client() as client:
        weekly = await client.read_skill("skill://weekly-status/SKILL.md")
        plan = await client.read_skill("skill://acme/plan/SKILL.md")

    assert dict(weekly.files) == stub.files["weekly-status"]
    assert plan.name == "plan"
    assert plan.description == "Plan the work"


@pytest.mark.asyncio
async def test_a_skill_that_cannot_be_served_leaves_the_others(stub: _Stub) -> None:
    stub.skills.append(_entry("broken"))
    stub.files["broken"] = {"SKILL.md": b"no frontmatter"}
    stub.skills.append(_entry("huge"))
    stub.file_errors["huge"] = 413
    stub.skills.append(_entry("down"))
    stub.file_errors["down"] = 500

    async with _client() as client:
        uris = {skill.uri for skill in await client.list_skills()}

    assert uris == {
        "skill://acme/plan/SKILL.md",
        "skill://weekly-status/SKILL.md",
        _GUIDE_URI,
    }


@pytest.mark.asyncio
async def test_a_skill_inside_another_skill_path_is_left_out(stub: _Stub) -> None:
    stub.skills.append(_entry("acme"))
    stub.files["acme"] = {"SKILL.md": _skill_md("acme", "Acme basics")}

    async with _client() as client:
        uris = {skill.uri for skill in await client.list_skills()}

    assert "skill://acme/SKILL.md" in uris
    assert "skill://acme/plan/SKILL.md" not in uris


@pytest.mark.asyncio
async def test_files_are_fetched_once_per_version(stub: _Stub) -> None:
    async with _client() as client:
        await client.list_skills()
        await client.list_skills()

    assert stub.file_requests == 2

    stub.skills[0]["version_id"] = str(uuid4())
    async with _client() as client:
        await client.list_skills()

    assert stub.file_requests == 3


@pytest.mark.asyncio
async def test_a_skill_the_api_could_not_return_is_asked_for_again(
    stub: _Stub,
) -> None:
    stub.file_errors["weekly-status"] = 500
    async with _client() as client:
        assert {skill.uri for skill in await client.list_skills()} == {
            "skill://acme/plan/SKILL.md",
            _GUIDE_URI,
        }

    del stub.file_errors["weekly-status"]
    async with _client() as client:
        uris = {skill.uri for skill in await client.list_skills()}

    assert "skill://weekly-status/SKILL.md" in uris


@pytest.mark.asyncio
async def test_reading_another_resource_does_not_load_skills(stub: _Stub) -> None:
    async with _client() as client:
        await client.read_resource("resource://skills")

    assert stub.file_requests == 0


@pytest.mark.asyncio
async def test_starting_the_server_loads_no_skills(stub: _Stub) -> None:
    # Startup runs with no user token.
    async with _client():
        pass

    assert stub.requests == []


@pytest.mark.asyncio
async def test_a_skill_that_moved_to_another_version_is_not_cached(
    stub: _Stub,
) -> None:
    stub.served_versions["weekly-status"] = str(uuid4())
    async with _client() as client:
        assert {skill.uri for skill in await client.list_skills()} == {
            "skill://acme/plan/SKILL.md",
            _GUIDE_URI,
        }

    del stub.served_versions["weekly-status"]
    async with _client() as client:
        uris = {skill.uri for skill in await client.list_skills()}

    assert "skill://weekly-status/SKILL.md" in uris


@pytest.mark.asyncio
async def test_a_read_of_a_changed_file_fails(stub: _Stub) -> None:
    async with _client() as client:
        await client.list_skills()
        stub.files["weekly-status"]["references/style.md"] = b"Long sentences."
        with pytest.raises(MCPError, match="changed"):
            await client.read_resource("skill://weekly-status/references/style.md")


@pytest.mark.asyncio
async def test_a_file_read_fetches_only_that_file(stub: _Stub) -> None:
    async with _client() as client:
        await client.list_skills()
        stub.params.clear()
        (contents,) = await client.read_resource(
            "skill://weekly-status/references/style.md"
        )

    assert {"name": "weekly-status", "path": "references/style.md"} in stub.params
    assert not any(params == {"name": "weekly-status"} for params in stub.params)
    assert isinstance(contents, TextResourceContents)
    assert contents.text == "Short sentences."


@pytest.mark.asyncio
async def test_a_token_without_chat_access_lists_only_the_guide(
    stub: _Stub, caplog: pytest.LogCaptureFixture
) -> None:
    stub.chat_access = False

    async with _client() as client:
        uris = {str(resource.uri) for resource in await client.list_resources()}
        skills = await client.list_skills()

    assert "resource://agents" in uris
    assert {uri for uri in uris if uri.endswith("/SKILL.md")} == {_GUIDE_URI}
    assert [skill.uri for skill in skills] == [_GUIDE_URI]
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]
