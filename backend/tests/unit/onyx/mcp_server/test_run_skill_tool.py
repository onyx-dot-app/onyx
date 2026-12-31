import json
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from fastmcp import Client
from fastmcp.exceptions import ToolError
from fastmcp.server.auth.auth import AccessToken
from mcp.types import TextResourceContents

import onyx.mcp_server.resources.skills as skills_resource_module
import onyx.mcp_server.tools.chat as chat_module
import onyx.mcp_server.tools.search as search_module
import onyx.mcp_server.tools.skills as skills_module
import onyx.mcp_server.utils as utils_module
from onyx.mcp_server.api import mcp_server
from tests.unit.onyx.mcp_server.tool_result import error_payload

_TOKEN = AccessToken(token="test-token", client_id="test", scopes=[])
_SESSION_ID = str(uuid4())


def _chat_response(**overrides: Any) -> dict[str, Any]:
    return {
        "answer": "Done [[1]](https://docs.example.com/a)",
        "answer_citationless": "Done",
        "top_documents": [
            {
                "document_id": "doc-a",
                "chunk_ind": 0,
                "semantic_identifier": "Doc A",
                "link": "https://docs.example.com/a",
                "blurb": "",
                "source_type": "web",
                "boost": 0,
                "hidden": False,
                "metadata": {},
                "match_highlights": [],
            }
        ],
        "citation_info": [{"citation_number": 1, "document_id": "doc-a"}],
        "message_id": 3,
        "chat_session_id": _SESSION_ID,
        **overrides,
    }


def _onyx_error(status: int, error_code: str) -> httpx.Response:
    return httpx.Response(
        status, json={"error_code": error_code, "detail": f"{error_code} detail"}
    )


@dataclass
class _Stub:
    skills: list[dict[str, Any]]
    agents: list[dict[str, Any]]
    chat_error: tuple[int, str] | None = None
    skills_error: tuple[int, str] | None = None
    chat_response: dict[str, Any] = field(default_factory=_chat_response)
    chat_requests: list[dict[str, Any]] = field(default_factory=list)


@pytest_asyncio.fixture
async def stub(monkeypatch: pytest.MonkeyPatch) -> AsyncGenerator[_Stub, None]:
    state = _Stub(
        skills=[
            {"name": "weekly-status", "description": "Write a status update"},
            {"name": "pptx", "description": "Make slides"},
        ],
        agents=[{"id": 7, "name": "Support", "description": None}],
    )

    def _handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/plugins/chat-skills"):
            if state.skills_error is not None:
                return _onyx_error(*state.skills_error)
            return httpx.Response(200, json=state.skills)
        if path.endswith("/persona"):
            return httpx.Response(200, json=state.agents)
        if path.endswith("/chat/send-chat-message"):
            state.chat_requests.append(json.loads(request.content))
            if state.chat_error is not None:
                return _onyx_error(*state.chat_error)
            return httpx.Response(200, json=state.chat_response)
        return httpx.Response(404, json={"detail": f"unexpected path {path}"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    monkeypatch.setattr(utils_module, "_http_client", client)
    for module in (
        chat_module,
        search_module,
        skills_module,
        skills_resource_module,
    ):
        monkeypatch.setattr(module, "require_access_token", lambda: _TOKEN)
    yield state
    await client.aclose()


async def _run(tool: str = "run_skill", **arguments: Any) -> dict[str, Any]:
    async with Client(mcp_server) as client:
        result = await client.call_tool(tool, arguments)
    assert isinstance(result.structured_content, dict)
    return result.structured_content


async def _run_error(**arguments: Any) -> str:
    async with Client(mcp_server) as client:
        with pytest.raises(ToolError) as exc:
            await client.call_tool("run_skill", arguments)
    payload = error_payload(exc.value)
    assert set(payload) == {"error"}
    return payload["error"]


@pytest.mark.asyncio
async def test_run_skill_sends_one_turn_with_the_skill_mention(stub: _Stub) -> None:
    output = await _run(skill="Weekly-Status", message="Write it", agent="support")

    (request,) = stub.chat_requests
    assert request["message"] == "Write it"
    assert request["mentions"] == [{"type": "skill", "name": "weekly-status"}]
    assert request["stream"] is False
    assert request["chat_session_info"] == {"persona_id": 7}
    assert output["answer"] == "Done [[1]](https://docs.example.com/a)"
    assert output["citations"] == [
        {"number": 1, "title": "Doc A", "url": "https://docs.example.com/a"}
    ]
    assert output["chat_session_id"] == _SESSION_ID
    assert output["chat_url"].endswith(f"/app?chatId={_SESSION_ID}")


@pytest.mark.asyncio
async def test_run_skill_without_agent_uses_the_default_agent(stub: _Stub) -> None:
    await _run(skill="pptx", message="Slides")

    assert stub.chat_requests[0]["chat_session_info"] == {}


@pytest.mark.asyncio
async def test_unknown_skill_fails_with_the_available_skills(stub: _Stub) -> None:
    error = await _run_error(skill="no-such-skill", message="Write it")

    assert error == ("Skill 'no-such-skill' not found. Available: pptx, weekly-status.")
    assert stub.chat_requests == []


@pytest.mark.asyncio
async def test_turn_waiting_on_the_user_fails_with_the_chat_link(
    stub: _Stub,
) -> None:
    stub.chat_response = _chat_response(
        pending_tool_approvals=[
            {
                "approval_id": "a1",
                "tool_call_id": "c1",
                "tool_name": "send_email",
                "display_name": "Send email",
                "arguments": {},
            }
        ]
    )

    error = await _run_error(skill="pptx", message="Slides")

    assert "Send email" in error
    assert f"/app?chatId={_SESSION_ID}" in error


@pytest.mark.asyncio
async def test_token_without_write_chat_is_told_how_to_get_it(stub: _Stub) -> None:
    stub.chat_error = (403, "INSUFFICIENT_PERMISSIONS")

    error = await _run_error(skill="pptx", message="Slides")

    assert "write:chat" in error


@pytest.mark.asyncio
async def test_token_without_read_chat_is_told_how_to_get_it(stub: _Stub) -> None:
    stub.skills_error = (403, "INSUFFICIENT_PERMISSIONS")

    error = await _run_error(skill="pptx", message="Slides")

    assert "read:chat" in error
    assert stub.chat_requests == []


@pytest.mark.asyncio
async def test_other_refusals_pass_their_own_reason_through(stub: _Stub) -> None:
    stub.chat_error = (403, "FEATURE_DISABLED")

    error = await _run_error(skill="pptx", message="Slides")

    assert error == "FEATURE_DISABLED detail"


@pytest.mark.asyncio
async def test_the_chat_tools_are_annotated_as_writes(stub: _Stub) -> None:
    del stub
    async with Client(mcp_server) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}

    for name in ("run_skill", "ask_onyx"):
        annotations = tools[name].annotations
        assert annotations is not None
        assert annotations.read_only_hint is False
        assert annotations.idempotent_hint is False


@pytest.mark.asyncio
async def test_skills_resource_lists_runnable_skills(stub: _Stub) -> None:
    async with Client(mcp_server) as client:
        (contents,) = await client.read_resource("resource://skills")

    assert isinstance(contents, TextResourceContents)
    assert json.loads(contents.text) == stub.skills


@pytest.mark.asyncio
async def test_ask_onyx_sends_one_turn_with_no_skill(stub: _Stub) -> None:
    output = await _run("ask_onyx", message="Is PROJ-1 open?", agent="support")

    (request,) = stub.chat_requests
    assert request["message"] == "Is PROJ-1 open?"
    assert "mentions" not in request
    assert request["stream"] is False
    assert request["chat_session_info"] == {"persona_id": 7}
    assert output["files"] == []
    assert output["chat_url"].endswith(f"/app?chatId={_SESSION_ID}")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "arguments",
    [
        {"tool": "ask_onyx", "message": "Make it"},
        {"tool": "run_skill", "skill": "pptx", "message": "Make it"},
    ],
)
async def test_published_files_come_back_once_at_their_last_version(
    stub: _Stub, arguments: dict[str, Any]
) -> None:
    artifact_id = str(uuid4())

    def _publish(**file: Any) -> dict[str, Any]:
        return {
            "tool_name": "artifact",
            "tool_arguments": {},
            "tool_result": "",
            "published_files": [
                {
                    "file_id": str(uuid4()),
                    "name": "risks.xlsx",
                    "path": "risks.xlsx",
                    "size": 1,
                    "mime_type": "application/xlsx",
                    **file,
                }
            ],
        }

    stub.chat_response = _chat_response(
        tool_calls=[
            _publish(artifact_id=artifact_id, version=1),
            _publish(artifact_id=artifact_id, version=2, title="Risks"),
            _publish(name="old.csv"),
        ]
    )

    risks, unversioned = (await _run(**arguments))["files"]

    assert risks["title"] == "Risks"
    assert risks["url"].endswith(f"/app/artifacts/{artifact_id}/v2")
    assert unversioned["name"] == "old.csv"
    assert unversioned["url"].endswith(f"/app?chatId={_SESSION_ID}")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("token", "has_note"), [("onyx_oat_abc", True), ("onyx_pat_abc", False)]
)
async def test_only_an_oauth_turn_explains_missing_actions(
    stub: _Stub, monkeypatch: pytest.MonkeyPatch, token: str, has_note: bool
) -> None:
    access_token = AccessToken(token=token, client_id="test", scopes=[])
    monkeypatch.setattr(chat_module, "require_access_token", lambda: access_token)

    async with Client(mcp_server) as client:
        result = await client.call_tool("ask_onyx", {"message": "Close PROJ-12"})

    assert len(stub.chat_requests) == 1
    output = result.structured_content
    assert output is not None
    assert ("chat_url" in (output["approval_note"] or "")) is has_note
