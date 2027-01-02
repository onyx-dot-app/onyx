"""Tools that run one new Onyx chat turn, and the turn they share."""

import asyncio
import time
from uuid import UUID

from fastmcp import Context
from fastmcp.exceptions import ToolError
from fastmcp.server.auth.auth import AccessToken
from mcp.types import ToolAnnotations

from onyx.auth.constants import OAUTH_PROVIDER_ACCESS_TOKEN_PREFIX
from onyx.chat.mention_models import SkillMention
from onyx.chat.models import ChatFullResponse
from onyx.configs.app_configs import WEB_DOMAIN
from onyx.configs.chat_configs import CHAT_RESPONSE_WAIT_TIMEOUT_S
from onyx.mcp_server.api import mcp_server
from onyx.mcp_server.models import ChatCitation, ChatFile, ChatTurnOutput
from onyx.mcp_server.tools.common import (
    FilterError,
    extract_error_detail,
    post_model,
    resolve_agent,
    tool_error,
)
from onyx.mcp_server.utils import api_url, lacks_permission, require_access_token
from onyx.server.metrics.mcp_common import MCPToolCallStatus
from onyx.server.metrics.mcp_server import (
    MCPServerToolName,
    record_mcp_server_tool_outcome,
)
from onyx.server.query_and_chat.models import (
    ChatSessionCreationRequest,
    SendMessageRequest,
)
from onyx.tools.tool_implementations.sandbox.models import PublishedFile, artifact_url
from onyx.utils.logger import setup_logger

logger = setup_logger()

# Proxies in front of the MCP server close a response that stays silent for
# minutes (the shipped nginx route allows 300s), and a turn can run longer.
_PROGRESS_INTERVAL_SECONDS = 15.0

NO_CHAT_ACCESS = (
    "Running a task or a skill in Onyx needs read:chat and write:chat access. "
    "Reconnect this app to Onyx to grant them, or use a personal access token "
    "with the write:chat scope."
)

# An OAuth turn runs with `ApprovalMode.NO_APPROVER`.
_NO_APPROVER_NOTE = (
    "This client cannot approve actions, so Onyx's agent did not see the app "
    "actions that need the user's approval. If the answer says that it has no "
    "tool for an action, do not tell the user that the app cannot do it. Tell "
    "them that the action can need their approval, and that they can open "
    "chat_url, ask for it again there and approve it."
)

WRITES_OPEN_WORLD = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=False,
    open_world_hint=True,
)


def chat_error(error: str) -> ToolError:
    return tool_error({"error": error})


def _chat_url(response: ChatFullResponse) -> str:
    return f"{WEB_DOMAIN.rstrip('/')}/app?chatId={response.chat_session_id}"


def _waiting_error(response: ChatFullResponse) -> str:
    waits_on = [request.display_name for request in response.pending_tool_approvals]
    if response.pending_tool_questions:
        waits_on.append("questions for you")
    return (
        f"Onyx stopped to wait for the user: {', '.join(waits_on)}. "
        f"Open {_chat_url(response)} to answer, and the task continues there."
    )


def _citations(response: ChatFullResponse) -> list[ChatCitation]:
    documents = {doc.document_id: doc for doc in response.top_documents}
    citations: list[ChatCitation] = []
    for citation in response.citation_info:
        doc = documents.get(citation.document_id)
        if doc is None:
            continue
        citations.append(
            ChatCitation(
                number=citation.citation_number,
                title=doc.semantic_identifier,
                url=doc.link,
            )
        )
    return citations


def _files(response: ChatFullResponse) -> list[ChatFile]:
    """The files the turn published, each once, at its last version."""
    latest: dict[UUID | str, PublishedFile] = {}
    for call in response.tool_calls:
        for file in call.published_files or []:
            key = file.artifact_id or file.file_id
            known = latest.get(key)
            if known is None or (file.version or 0) >= (known.version or 0):
                latest[key] = file
    return [
        ChatFile(
            name=file.name,
            title=file.title,
            mime_type=file.mime_type,
            url=(
                artifact_url(file.artifact_id, file.version)
                if file.artifact_id is not None and file.version is not None
                else _chat_url(response)
            ),
        )
        for file in latest.values()
    ]


async def run_chat_turn(
    message: str,
    agent: str | None,
    skill_name: str | None,
    label: str,
    access_token: AccessToken,
    ctx: Context,
) -> ChatTurnOutput:
    """Send `message` as a new chat and wait for the answer. `label` names the
    work in progress notifications."""
    start = time.monotonic()
    agent = (agent or "").strip() or None
    try:
        persona_id = await resolve_agent(agent, access_token) if agent else None
    except FilterError as err:
        raise chat_error(str(err)) from err

    request = SendMessageRequest(
        message=message,
        chat_session_info=(
            ChatSessionCreationRequest()
            if persona_id is None
            else ChatSessionCreationRequest(persona_id=persona_id)
        ),
        stream=False,
    )
    if skill_name is not None:
        # `post_model` drops unset fields, and the API needs the discriminator.
        request.mentions = [SkillMention(type="skill", name=skill_name)]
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
                await ctx.report_progress(time.monotonic() - start, message=label)
        response = turn.result()
    finally:
        turn.cancel()

    if lacks_permission(response):
        raise chat_error(NO_CHAT_ACCESS)
    if not response.is_success:
        raise chat_error(extract_error_detail(response))

    payload = ChatFullResponse.model_validate_json(response.content)
    if payload.pending_tool_approvals or payload.pending_tool_questions:
        raise chat_error(_waiting_error(payload))
    if payload.error_msg:
        raise chat_error(
            f"The Onyx chat failed: {payload.error_msg} See {_chat_url(payload)}."
        )
    if payload.chat_session_id is None:
        raise chat_error("Onyx returned no chat session.")

    return ChatTurnOutput(
        answer=payload.answer,
        approval_note=(
            _NO_APPROVER_NOTE
            if access_token.token.startswith(OAUTH_PROVIDER_ACCESS_TOKEN_PREFIX)
            else None
        ),
        citations=_citations(payload),
        files=_files(payload),
        chat_session_id=payload.chat_session_id,
        chat_url=_chat_url(payload),
    )


@mcp_server.tool(
    title="Give Onyx a task in connected apps or files",
    annotations=WRITES_OPEN_WORLD,
)
async def ask_onyx(
    message: str,
    ctx: Context,
    agent: str | None = None,
) -> ChatTurnOutput:
    """
    Give Onyx's own agent a task, and return its answer and the files it made.

    Use it for work that needs more than search: live data or an action in an
    app the user connected to Onyx (such as Jira, Slack, Gmail or GitHub), or a
    file made in Onyx (spreadsheet, document, PDF, chart, web page). To answer
    a question from company knowledge, call `search_indexed_documents`
    instead: it is faster and shows you the sources. For a named Onyx skill,
    or a slide deck (`onyx:pptx`), call `run_skill`.

    The task runs as a new Onyx chat, which the user sees in their history.
    Onyx sees only `message`, not this conversation: include the goal, the
    facts and links it needs, and for an app the exact target. Onyx can change
    data in the user's apps with no further confirmation, so ask only for
    changes the user requested. When you wrote the text of a message to other
    people, show it to the user and wait for their yes before this call.

    `agent` runs the chat as a named Onyx agent, resolved the same way as for
    `search_indexed_documents`. Without it, the default agent runs it.

    A task can take minutes. Do not send it again after a timeout: it can
    still be running. A client that signed in with OAuth gets no approval
    requests or questions, and ``approval_note`` says what to tell the user
    when an action is missing. With a personal access token, a task that
    stops to ask fails with a link to the chat, where the user can answer.

    Returns ``{"answer", "approval_note", "citations": [{number, title, url}],
    "files": [{name, title, mime_type, url}], "chat_session_id",
    "chat_url"}``. Give the user the ``url`` of each file: it opens with their
    Onyx login. Empty ``files`` means that no file was made.

    Example usage:
    ```
    {
        "message": "Make an XLSX of these open risks, one row each, with columns Risk, Owner, Due date, Source link. Publish the finished file. Risks: ..."
    }
    ```
    """
    start = time.monotonic()
    logger.info("Onyx MCP Server: ask onyx: agent=%s", agent)
    outcome = MCPToolCallStatus.ERROR
    try:
        output = await run_chat_turn(
            message=message,
            agent=agent,
            skill_name=None,
            label="Onyx is working on the task",
            access_token=require_access_token(),
            ctx=ctx,
        )
        outcome = MCPToolCallStatus.SUCCESS
        return output
    except ToolError:
        raise
    except Exception as err:
        logger.error("Onyx MCP Server: ask onyx error: %s", err, exc_info=True)
        raise chat_error(f"The Onyx task failed: {err}") from err
    finally:
        record_mcp_server_tool_outcome(MCPServerToolName.ASK_ONYX, start, outcome)
