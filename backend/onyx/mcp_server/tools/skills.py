"""Tool that runs an Onyx skill as one chat turn."""

import asyncio
import time

import httpx
from fastmcp import Context
from fastmcp.exceptions import ToolError
from fastmcp.server.auth.auth import AccessToken
from mcp.types import ToolAnnotations

from onyx.chat.mention_models import SkillMention
from onyx.chat.models import ChatFullResponse
from onyx.configs.app_configs import WEB_DOMAIN
from onyx.configs.chat_configs import CHAT_RESPONSE_WAIT_TIMEOUT_S
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.mcp_server.api import mcp_server
from onyx.mcp_server.models import RunSkillOutput, SkillCitation
from onyx.mcp_server.tools.common import (
    FilterError,
    extract_error_detail,
    match_by_name,
    post_model,
    resolve_agent,
    tool_error,
    unknown_value_error,
)
from onyx.mcp_server.utils import api_url, get_accessible_skills, require_access_token
from onyx.server.metrics.mcp_common import MCPToolCallStatus
from onyx.server.metrics.mcp_server import (
    MCPServerToolName,
    record_mcp_server_tool_outcome,
)
from onyx.server.query_and_chat.models import (
    ChatSessionCreationRequest,
    SendMessageRequest,
)
from onyx.utils.logger import setup_logger

logger = setup_logger()

# Proxies in front of the MCP server close a response that stays silent for
# minutes (the shipped nginx route allows 300s), and a skill turn can run longer.
_PROGRESS_INTERVAL_SECONDS = 15.0

_NO_CHAT_ACCESS = (
    "Running a skill needs read:chat and write:chat access. Reconnect this app "
    "to Onyx to grant them, or use a personal access token with the write:chat "
    "scope."
)

_WRITES_OPEN_WORLD = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=False,
    open_world_hint=True,
)


def _lacks_permission(response: httpx.Response) -> bool:
    """A 403 for the token's scope, not for another reason such as a feature
    that is off."""
    if response.status_code != OnyxErrorCode.INSUFFICIENT_PERMISSIONS.status_code:
        return False
    try:
        code = response.json().get("error_code")
    except ValueError:
        return False
    return OnyxErrorCode.for_code(code) is OnyxErrorCode.INSUFFICIENT_PERMISSIONS


async def _resolve_skill_name(skill: str, access_token: AccessToken) -> str:
    try:
        accessible_skills = await get_accessible_skills(access_token)
    except httpx.HTTPStatusError as err:
        if _lacks_permission(err.response):
            raise _skill_error(_NO_CHAT_ACCESS) from err
        raise
    matches = match_by_name(skill, accessible_skills)
    if len(matches) != 1:
        raise FilterError(
            unknown_value_error(
                "Skill",
                skill,
                (entry.name for entry in accessible_skills),
                "Read the `skills` resource for the current list.",
            )
        )
    return matches[0].name


def _skill_error(error: str) -> ToolError:
    return tool_error({"error": error})


def _chat_url(response: ChatFullResponse) -> str:
    return f"{WEB_DOMAIN.rstrip('/')}/app?chatId={response.chat_session_id}"


def _waiting_error(response: ChatFullResponse) -> str:
    waits_on = [request.display_name for request in response.pending_tool_approvals]
    if response.pending_tool_questions:
        waits_on.append("questions for you")
    return (
        f"The skill stopped to wait for the user: {', '.join(waits_on)}. "
        f"Open {_chat_url(response)} to answer, and the skill continues there."
    )


def _citations(response: ChatFullResponse) -> list[SkillCitation]:
    documents = {doc.document_id: doc for doc in response.top_documents}
    citations: list[SkillCitation] = []
    for citation in response.citation_info:
        doc = documents.get(citation.document_id)
        if doc is None:
            continue
        citations.append(
            SkillCitation(
                number=citation.citation_number,
                title=doc.semantic_identifier,
                url=doc.link,
            )
        )
    return citations


@mcp_server.tool(title="Run an Onyx skill", annotations=_WRITES_OPEN_WORLD)
async def run_skill(
    skill: str,
    message: str,
    ctx: Context,
    agent: str | None = None,
) -> RunSkillOutput:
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
    requests or questions: an action that would ask the user is refused, and
    the skill cannot use the user's own Chrome or edit skills. With a personal
    access token, a skill that stops to ask fails with a link to the chat,
    where the user can answer.

    Returns ``{"answer", "citations": [{number, title, url}],
    "chat_session_id", "chat_url"}``. ``answer`` is Markdown, with citations as
    ``[[n]](url)`` links. ``chat_url`` opens the chat in Onyx, with any files
    the skill made.

    Example usage:
    ```
    {
        "skill": "weekly-status",
        "message": "Write this week's status update for the platform team",
        "agent": "Engineering Support"
    }
    ```
    """
    _start = time.monotonic()
    skill = skill.strip()
    agent = (agent or "").strip() or None
    logger.info("Onyx MCP Server: run skill: skill='%s', agent=%s", skill, agent)

    access_token = require_access_token()
    outcome = MCPToolCallStatus.ERROR
    try:
        try:
            skill_name = await _resolve_skill_name(skill, access_token)
            persona_id = await resolve_agent(agent, access_token) if agent else None
        except FilterError as err:
            raise _skill_error(str(err)) from err

        request = SendMessageRequest(
            message=message,
            # `post_model` drops unset fields, and the API needs the
            # discriminator.
            mentions=[SkillMention(type="skill", name=skill_name)],
            chat_session_info=(
                ChatSessionCreationRequest()
                if persona_id is None
                else ChatSessionCreationRequest(persona_id=persona_id)
            ),
            stream=False,
        )
        turn = asyncio.create_task(
            post_model(
                api_url("/chat/send-chat-message"),
                request,
                access_token,
                timeout_seconds=CHAT_RESPONSE_WAIT_TIMEOUT_S,
            )
        )
        try:
            while not turn.done():
                await asyncio.wait({turn}, timeout=_PROGRESS_INTERVAL_SECONDS)
                if not turn.done():
                    await ctx.report_progress(
                        time.monotonic() - _start,
                        message=f"Running skill {skill_name}",
                    )
            response = turn.result()
        finally:
            turn.cancel()

        if _lacks_permission(response):
            raise _skill_error(_NO_CHAT_ACCESS)
        if not response.is_success:
            raise _skill_error(extract_error_detail(response))

        payload = ChatFullResponse.model_validate_json(response.content)
        if payload.pending_tool_approvals or payload.pending_tool_questions:
            raise _skill_error(_waiting_error(payload))
        if payload.error_msg:
            raise _skill_error(
                f"The skill failed: {payload.error_msg} See {_chat_url(payload)}."
            )
        if payload.chat_session_id is None:
            raise _skill_error("Onyx returned no chat session.")

        outcome = MCPToolCallStatus.SUCCESS
        return RunSkillOutput(
            answer=payload.answer,
            citations=_citations(payload),
            chat_session_id=payload.chat_session_id,
            chat_url=_chat_url(payload),
        )
    except ToolError:
        raise
    except Exception as err:
        logger.error("Onyx MCP Server: run skill error: %s", err, exc_info=True)
        raise _skill_error(f"Running the skill failed: {err}") from err
    finally:
        record_mcp_server_tool_outcome(MCPServerToolName.RUN_SKILL, _start, outcome)
