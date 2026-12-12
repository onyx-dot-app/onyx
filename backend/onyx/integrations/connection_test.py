"""A safe call that shows an admin whether an integration works with the
caller's sign-in: the tool list of an MCP server, or the first read-only
action that needs no argument, run as chat runs it."""

from sqlalchemy.orm import Session

from onyx.agents.tools import CancellationSignal, ToolInvocation
from onyx.db.enums import IntegrationKind
from onyx.db.models import Integration, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.file_store import get_default_file_store
from onyx.integrations.actions import integration_actions
from onyx.integrations.call_credentials import resolve_call_credentials
from onyx.integrations.connections import ConnectionProblem
from onyx.integrations.integration_catalog import load_mcp_server_config
from onyx.integrations.kinds.api import ApiKindHandler
from onyx.integrations.kinds.models import ChatToolContext
from onyx.integrations.registry import get_kind_handler
from onyx.integrations.service import (
    action_can_test,
    load_mcp_actions_for_test__no_commit,
)
from onyx.llm.models import ToolResult
from onyx.server.features.integrations.models import ConnectionTestResult
from onyx.tools.models import (
    CustomToolCallSummary,
    CustomToolUserFileSnapshot,
    ToolContext,
)


def run_connection_test__no_commit(
    user: User, integration: Integration, action_key: str | None, db_session: Session
) -> ConnectionTestResult:
    credentials = resolve_call_credentials(integration, user, db_session)
    if isinstance(credentials, ConnectionProblem):
        return ConnectionTestResult(outcome="not_connected", detail=credentials.reason)
    if action_key is None and integration.kind is IntegrationKind.MCP:
        try:
            listing = load_mcp_actions_for_test__no_commit(
                user, integration, db_session
            )
        except OnyxError as error:
            return ConnectionTestResult(outcome="failed", detail=error.detail)
        failed = [
            endpoint.url
            for endpoint in load_mcp_server_config(
                integration, db_session
            ).enabled_endpoints
            if endpoint.mcp_server_id in listing.failed_server_ids
        ]
        return ConnectionTestResult(
            outcome="failed" if failed else "passed",
            detail=f"These servers did not answer: {', '.join(failed)}."
            if failed
            else None,
            action_count=len(listing.actions),
        )
    actions = integration_actions(integration.id, db_session)
    count = len(actions)
    if integration.kind is IntegrationKind.API:
        # A row saved before actions listed their required arguments does
        # not list them, so the check reads the spec as it is now.
        testable = {
            spec.key
            for spec in ApiKindHandler().discover_actions(integration, db_session)
            if action_can_test(spec)
        }
    else:
        testable = {a.key for a in actions if action_can_test(a)}
    action = next(
        (
            a
            for a in actions
            if a.key in testable and (action_key is None or a.key == action_key)
        ),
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
                k: v["default"]
                for k, v in properties.items()
                if isinstance(v, dict) and "default" in v
            },
            cancellation=CancellationSignal(),
            update=lambda _: None,
        ),
        ToolContext(),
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
    error = not isinstance(outcome, ToolResult) or outcome.is_error
    return ConnectionTestResult(
        outcome="failed" if error else "passed",
        status_code=(
            details.status_code
            if details.status_code is not None or details.error is None
            else details.error.status_code
        )
        if isinstance(details, CustomToolCallSummary)
        else None,
        detail=outcome.content[:300]
        if error and isinstance(outcome, ToolResult)
        else None,
        action_count=count,
    )
