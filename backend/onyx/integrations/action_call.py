"""One call of an integration action outside a chat turn, made as chat makes
it: the kind builds the chat tool of the action, and the tool sends the call."""

from pydantic import JsonValue
from sqlalchemy.orm import Session

from onyx.agents.tools import ToolInvocation, ToolOutcome
from onyx.db.models import Integration, IntegrationAction, User
from onyx.file_store.file_store import get_default_file_store
from onyx.integrations.kinds.models import ChatToolContext
from onyx.integrations.models import CallCredentials
from onyx.integrations.registry import get_kind_handler
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.models import ToolResult
from onyx.tools.interface import Tool
from onyx.tools.models import (
    CustomToolCallSummary,
    CustomToolUserFileSnapshot,
    ToolCallLimits,
    ToolContext,
)


def build_action_tool(
    user: User | None,
    integration: Integration,
    action: IntegrationAction,
    credentials: CallCredentials,
    db_session: Session,
) -> Tool | None:
    """The chat tool of the action for a call by `user` (None: no user) with
    `credentials`. None when the kind gives the action no tool. The caller
    checks the policy of the action."""
    tools = get_kind_handler(integration.kind).build_chat_tools(
        integration,
        [action],
        ChatToolContext(
            user_id=user.id if user is not None else None,
            user_email=user.email if user is not None else None,
            credentials=credentials,
        ),
        db_session,
    )
    return tools[0] if tools else None


def run_action_tool(
    tool: Tool,
    arguments: dict[str, JsonValue],
    *,
    call_id: str,
    cancellation: CancellationSignal,
    limits: ToolCallLimits | None = None,
) -> ToolOutcome:
    outcome = tool.run(
        ToolInvocation(
            call_id=call_id,
            arguments=arguments,
            cancellation=cancellation,
            update=lambda _: None,
        ),
        ToolContext(call_limits=limits),
    )
    details = outcome.details if isinstance(outcome, ToolResult) else None
    # No chat refers to a file that the call saved, so no chat delete
    # removes it.
    if isinstance(details, CustomToolCallSummary) and isinstance(
        details.tool_result, CustomToolUserFileSnapshot
    ):
        file_store = get_default_file_store()
        for file_id in details.tool_result.file_ids:
            file_store.delete_file(file_id, error_on_missing=False)
    return outcome
