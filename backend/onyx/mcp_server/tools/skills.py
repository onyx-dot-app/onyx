"""Tool that runs an Onyx skill as one chat turn."""

import time

import httpx
from fastmcp import Context
from fastmcp.exceptions import ToolError
from fastmcp.server.auth.auth import AccessToken

from onyx.mcp_server.api import mcp_server
from onyx.mcp_server.models import ChatTurnOutput
from onyx.mcp_server.tools.chat import (
    NO_CHAT_ACCESS,
    WRITES_OPEN_WORLD,
    chat_error,
    run_chat_turn,
)
from onyx.mcp_server.tools.common import match_by_name, unknown_value_error
from onyx.mcp_server.utils import (
    get_accessible_skills,
    lacks_permission,
    require_access_token,
)
from onyx.server.metrics.mcp_common import MCPToolCallStatus
from onyx.server.metrics.mcp_server import (
    MCPServerToolName,
    record_mcp_server_tool_outcome,
)
from onyx.utils.logger import setup_logger

logger = setup_logger()


async def _resolve_skill_name(skill: str, access_token: AccessToken) -> str:
    try:
        accessible_skills = await get_accessible_skills(access_token)
    except httpx.HTTPStatusError as err:
        if lacks_permission(err.response):
            raise chat_error(NO_CHAT_ACCESS) from err
        raise
    matches = match_by_name(skill, accessible_skills)
    if len(matches) != 1:
        raise chat_error(
            unknown_value_error(
                "Skill",
                skill,
                (entry.name for entry in accessible_skills),
                "Read the `skills` resource for the current list.",
            )
        )
    return matches[0].name


@mcp_server.tool(title="Run an Onyx skill", annotations=WRITES_OPEN_WORLD)
async def run_skill(
    skill: str,
    message: str,
    ctx: Context,
    agent: str | None = None,
) -> ChatTurnOutput:
    """
    Run one of the user's Onyx skills on a message and return the answer.

    The skill runs as a new Onyx chat: the user sees it in their Onyx chat
    history, and the skill can use the agent's tools, such as search, actions
    and the sandbox, which can change data outside Onyx. Use this tool when
    the user asks Onyx to run the skill, wants the answer saved in Onyx, or
    names a skill that has no `skill://` resource, such as a built-in. To
    follow one of the user's custom skills yourself, read it from its
    `skill://` resource.

    `skill` is a skill name from the `skills` resource. Pass the name the user
    gave you; no lookup call is needed first. A name that does not resolve
    returns an error naming the available skills when there are few of them.
    `message` is what the skill should work on, written as the user would ask
    it in Onyx.
    `agent` runs the chat as a named Onyx agent, resolved the same way as for
    `search_indexed_documents`. Without it, the default agent runs it.

    A turn can take minutes. An app connected through OAuth gets no approval
    requests or questions: ``approval_note`` says what to tell the user when
    an action is missing. The skill also cannot use the user's own Chrome or
    edit skills there. With a personal
    access token, a skill that stops to ask fails with a link to the chat,
    where the user can answer.

    Returns ``{"answer", "approval_note", "citations": [{number, title, url}],
    "files": [{name, title, mime_type, url}], "chat_session_id",
    "chat_url"}``. ``answer`` is Markdown, with citations as ``[[n]](url)``
    links. Give the user the ``url`` of each file the skill made: it opens
    with their Onyx login. ``chat_url`` opens the chat in Onyx.

    Example usage:
    ```
    {
        "skill": "weekly-status",
        "message": "Write this week's status update for the platform team",
        "agent": "Engineering Support"
    }
    ```
    """
    start = time.monotonic()
    skill = skill.strip()
    logger.info("Onyx MCP Server: run skill: skill='%s', agent=%s", skill, agent)

    access_token = require_access_token()
    outcome = MCPToolCallStatus.ERROR
    try:
        skill_name = await _resolve_skill_name(skill, access_token)
        output = await run_chat_turn(
            message=message,
            agent=agent,
            skill_name=skill_name,
            label=f"Running skill {skill_name}",
            access_token=access_token,
            ctx=ctx,
        )
        outcome = MCPToolCallStatus.SUCCESS
        return output
    except ToolError:
        raise
    except Exception as err:
        logger.error("Onyx MCP Server: run skill error: %s", err, exc_info=True)
        raise chat_error(f"Running the skill failed: {err}") from err
    finally:
        record_mcp_server_tool_outcome(MCPServerToolName.RUN_SKILL, start, outcome)
