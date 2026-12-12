"""A safe call that shows an admin whether an integration works with the
caller's sign-in: the tool list of an MCP server, or the first read-only
action that needs no argument, run as chat runs it."""

from sqlalchemy.orm import Session

from onyx.agents.tools import CancellationSignal, ToolInvocation
from onyx.db.enums import IntegrationKind
from onyx.db.models import Integration, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.actions import integration_actions
from onyx.integrations.call_credentials import resolve_call_credentials
from onyx.integrations.connections import ConnectionProblem
from onyx.integrations.kinds.models import ChatToolContext
from onyx.integrations.registry import get_kind_handler
from onyx.integrations.service import action_can_test, refresh_actions__no_commit
from onyx.llm.models import ToolResult
from onyx.server.features.integrations.models import ConnectionTestResult
from onyx.tools.models import CustomToolCallSummary, ToolContext


def run_connection_test__no_commit(
    user: User, integration: Integration, action_key: str | None, db_session: Session
) -> ConnectionTestResult:
    credentials = resolve_call_credentials(integration, user, db_session)
    if isinstance(credentials, ConnectionProblem):
        return ConnectionTestResult(outcome="not_connected", detail=credentials.reason)
    if action_key is None and integration.kind is IntegrationKind.MCP:
        try:
            refresh_actions__no_commit(user, integration, db_session)
        except OnyxError as error:
            return ConnectionTestResult(outcome="failed", detail=error.detail)
    actions = integration_actions(integration.id, db_session)
    count = len(actions)
    if action_key is None and integration.kind is IntegrationKind.MCP:
        return ConnectionTestResult(outcome="passed", action_count=count)
    action = next(
        (a for a in actions if action_can_test(a) and a.key == (action_key or a.key)),
        None,
    )
    if action is None:
        if action_key is not None:
            raise OnyxError(OnyxErrorCode.INVALID_INPUT, "This action is not safe.")
        return ConnectionTestResult(outcome="no_safe_call", action_count=count)
    tools = get_kind_handler(integration.kind).build_chat_tools(
        integration,
        [action],
        ChatToolContext(
            user_id=user.id, user_email=user.email, credentials=credentials
        ),
        db_session,
    )
    if not tools:
        return ConnectionTestResult(outcome="no_safe_call", action_count=count)
    # A server can require a parameter that the spec gives a default.
    properties = (action.input_schema or {}).get("properties") or {}
    outcome = tools[0].run(
        ToolInvocation(
            call_id=f"integration-test-{integration.id}",
            arguments={
                k: v["default"] for k, v in properties.items() if "default" in v
            },
            cancellation=CancellationSignal(),
            update=lambda _: None,
        ),
        ToolContext(),
    )
    details = outcome.details if isinstance(outcome, ToolResult) else None
    error = not isinstance(outcome, ToolResult) or outcome.is_error
    return ConnectionTestResult(
        outcome="failed" if error else "passed",
        status_code=details.status_code
        if isinstance(details, CustomToolCallSummary)
        else None,
        detail=outcome.content[:300]
        if error and isinstance(outcome, ToolResult)
        else None,
        action_count=count,
    )
