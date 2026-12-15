"""The MCP server runs a user's custom skill as one chat turn."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID, uuid4

from mcp import ClientSession
from mcp.types import CallToolResult, TextContent, TextResourceContents

from onyx.db.enums import Permission
from onyx.skills.bundle import build_skill_md
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.mock_llm import MockLLMScript
from tests.integration.common_utils.managers.skill import SkillManager
from tests.integration.common_utils.test_models import (
    DATestChatSession,
    DATestUser,
)
from tests.integration.mock_services.mock_llm_server.models import (
    Reply,
    RequestConditions,
)
from tests.integration.tests.mcp.test_mcp_server_search import (
    auth_headers,
    run_with_mcp_session,
)


def _call(headers: dict[str, str], arguments: dict[str, Any]) -> CallToolResult:
    async def _action(session: ClientSession) -> CallToolResult:
        await session.initialize()
        return await session.call_tool("run_skill", arguments)

    return run_with_mcp_session(headers, _action)


def _error(result: CallToolResult) -> str:
    assert result.is_error, result
    (block,) = result.content
    assert isinstance(block, TextContent)
    return json.loads(block.text)["error"]


def test_mcp_lists_and_runs_a_custom_skill(
    admin_user: DATestUser, mock_llm: MockLLMScript
) -> None:
    description = f"Write release notes {uuid4().hex[:8]}."
    instructions = f"Group the notes by area. Marker {uuid4().hex}."
    skill = SkillManager.create_from_editor(
        admin_user,
        name=f"mcp-skill-{uuid4().hex[:8]}",
        description=description,
        instructions_markdown=instructions,
    )
    skill_md = build_skill_md(
        name=skill.name, description=description, instructions_markdown=instructions
    )
    answer = f"Notes grouped by area {uuid4().hex}."
    # The reply needs the skill's SKILL.md in the prompt, so a turn that
    # dropped the mention gets no answer.
    mock_llm.conversation(
        "chat",
        Reply(
            text=answer,
            conditions=RequestConditions(
                prompt_contains=[f"<skill>\n<name>{skill.name}</name>\n{skill_md}"]
            ),
        ),
    )
    headers = auth_headers(
        admin_user, "mcp-run-skill", [Permission.READ_SEARCH, Permission.WRITE_CHAT]
    )

    (contents,) = run_with_mcp_session(headers, _read_skills).contents
    assert isinstance(contents, TextResourceContents)
    assert skill.name in {entry["name"] for entry in json.loads(contents.text)}

    result = _call(headers, {"skill": skill.name, "message": "This week's notes"})

    assert not result.is_error, result
    output = result.structured_content
    assert output is not None
    assert output["answer"] == answer
    chat_session_id = UUID(output["chat_session_id"])
    assert output["chat_url"].endswith(f"/app?chatId={chat_session_id}")
    history = ChatSessionManager.get_chat_history(
        DATestChatSession(id=chat_session_id, persona_id=0, description=""),
        admin_user,
    )
    assert [message.message for message in history][-2:] == [
        "This week's notes",
        answer,
    ]


def test_mcp_run_skill_rejects_unknown_skill_and_missing_scope(
    admin_user: DATestUser,
) -> None:
    write_headers = auth_headers(
        admin_user, "mcp-run-skill-unknown", [Permission.WRITE_CHAT]
    )
    unknown = _error(_call(write_headers, {"skill": "no-such-skill", "message": "x"}))
    assert unknown.startswith("Skill 'no-such-skill' not found.")

    read_headers = auth_headers(
        admin_user, "mcp-run-skill-read-only", [Permission.READ_CHAT]
    )
    skill = SkillManager.create_from_editor(
        admin_user,
        name=f"mcp-scope-{uuid4().hex[:8]}",
        description="Scope check.",
        instructions_markdown="Nothing.",
    )
    denied = _error(_call(read_headers, {"skill": skill.name, "message": "x"}))
    assert "write:chat" in denied


async def _read_skills(session: ClientSession) -> Any:
    await session.initialize()
    return await session.read_resource("resource://skills")
