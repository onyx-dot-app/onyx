"""A safe call that shows an admin whether an integration works with the
caller's sign-in: the tool list of an MCP server, or the first read-only
action that needs no argument, run as chat runs it."""

from collections.abc import Mapping

from sqlalchemy.orm import Session

from onyx.agents.tools import CancellationSignal, ToolInvocation
from onyx.db.enums import IntegrationAuthMethod, IntegrationAuthMode, IntegrationKind
from onyx.db.integration import list_integration_actions
from onyx.db.models import Integration, IntegrationAction, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.file_store import get_default_file_store
from onyx.integrations.call_credentials import resolve_call_credentials
from onyx.integrations.connection_models import (
    ConnectionSecret,
    ConnectionState,
    credential_forbidden_detail,
    credential_refused_detail,
)
from onyx.integrations.connections import (
    ConnectionProblem,
    MissingHeaderValueError,
    checked_credential_fields,
    render_headers,
)
from onyx.integrations.integration_catalog import load_mcp_server_config
from onyx.integrations.kinds.models import ChatToolContext
from onyx.integrations.models import OTHER_REQUEST_ACTION_KEY, CallCredentials
from onyx.integrations.registry import get_kind_handler
from onyx.integrations.service import (
    load_mcp_actions_for_test__no_commit,
    safe_test_actions,
)
from onyx.llm.models import ToolResult
from onyx.server.features.integrations.models import ConnectionTestResult
from onyx.tools.models import (
    CustomToolCallSummary,
    CustomToolUserFileSnapshot,
    ToolContext,
)
from onyx.tools.tool_implementations.api_app.graphql_tool import graphql_error_message
from onyx.utils.logger import setup_logger

logger = setup_logger()


def run_connection_test__no_commit(
    user: User, integration: Integration, action_id: int | None, db_session: Session
) -> ConnectionTestResult:
    credentials = resolve_call_credentials(integration, user, db_session)
    if isinstance(credentials, ConnectionProblem):
        # Only a manager runs the test, and a manager connects the
        # organization account: "Ask your admin" does not apply.
        organization_not_set_up = (
            integration.auth_mode is IntegrationAuthMode.SHARED
            and credentials.code is ConnectionState.NOT_SET_UP
        )
        return ConnectionTestResult(
            outcome="not_connected",
            detail="Connect the organization account first."
            if organization_not_set_up
            else credentials.reason,
        )
    if action_id is None and integration.kind is IntegrationKind.MCP:
        endpoints = load_mcp_server_config(integration, db_session).enabled_endpoints
        if not endpoints:
            return ConnectionTestResult(outcome="no_safe_call")
        try:
            listing = load_mcp_actions_for_test__no_commit(
                user, integration, db_session
            )
        except OnyxError as error:
            return ConnectionTestResult(outcome="failed", detail=error.detail)
        failed = [
            endpoint.url
            for endpoint in endpoints
            if endpoint.mcp_server_id not in listing.listed_server_ids
        ]
        return ConnectionTestResult(
            outcome="failed" if failed else "passed",
            detail=f"These servers did not answer: {', '.join(failed)}."
            if failed
            else None,
            action_count=len(listing.actions),
        )
    actions = list_integration_actions(integration.id, db_session)
    # The count matches the review of the add flow, which does not list the
    # other-request action.
    count = sum(
        action.available and action.key != OTHER_REQUEST_ACTION_KEY
        for action in actions
    )
    safe = safe_test_actions(integration, actions, db_session)
    action = next(
        (a for a in safe if action_id is None or a.id == action_id),
        None,
    )
    if action is None:
        if action_id is not None:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT, _not_testable(actions, action_id)
            )
        return ConnectionTestResult(outcome="no_safe_call", action_count=count)
    return _run_action(user, integration, action, credentials, count, db_session)


def _run_action(
    user: User | None,
    integration: Integration,
    action: IntegrationAction,
    credentials: CallCredentials,
    count: int,
    db_session: Session,
) -> ConnectionTestResult:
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
    if not tools:
        return ConnectionTestResult(outcome="no_safe_call", action_count=count)
    # A server can require a parameter that the spec gives a default. The
    # built tool has the defaults with the user values, such as USER_ID, in
    # place.
    properties = tools[0].tool_definition().parameters.get("properties")
    if not isinstance(properties, dict):
        properties = {}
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
    status_code = (
        (
            details.status_code
            if details.status_code is not None or details.error is None
            else details.error.status_code
        )
        if isinstance(details, CustomToolCallSummary)
        else None
    )
    detail = (
        outcome.content[:300] if error and isinstance(outcome, ToolResult) else None
    )
    # Only a 401 refuses the credential; the tool call marks it Needs
    # reconnect, as in chat. A 403 can refuse only the resource of this one
    # call, so the connection stays as it is.
    if error and integration.auth_method is not None:
        if status_code == 401:
            detail = credential_refused_detail(
                integration.name, integration.auth_method
            )
        elif status_code == 403:
            detail = credential_forbidden_detail(
                integration.name, integration.auth_method
            )
    # A GraphQL server reports a failed call with a 2xx status and an
    # `errors` list; its first message says more than the status.
    api_error = (
        graphql_error_message(details.tool_result)
        if error
        and isinstance(details, CustomToolCallSummary)
        and status_code is not None
        and 200 <= status_code < 300
        else None
    )
    if api_error is not None:
        status_code = None
        detail = f"The API answered with an error: {api_error.rstrip('.')}."
    return ConnectionTestResult(
        outcome="failed" if error else "passed",
        status_code=status_code,
        detail=detail,
        action_count=count,
    )


def check_api_key_fields(
    integration: Integration,
    user: User | None,
    fields: Mapping[str, str],
    db_session: Session,
) -> None:
    """Call the first safe action of an API key REST or GraphQL integration
    with the key in ``fields``, before the save. Raises CREDENTIAL_INVALID
    when the service refuses the key with a 401, as the check of an MCP key
    does. With no safe action, or on another failure, the save goes on: a
    service that is down does not block it, and a 403 can refuse only the
    resource of the safe action, not the key. ``user`` is None for the
    organization connection."""
    if (
        integration.kind is not IntegrationKind.API
        or integration.auth_method is not IntegrationAuthMethod.API_KEY
    ):
        return
    fields = checked_credential_fields(integration, fields)
    actions = list_integration_actions(integration.id, db_session)
    safe = safe_test_actions(integration, actions, db_session)
    if not safe:
        return
    try:
        headers = render_headers(
            integration.header_template,
            ConnectionSecret(fields=dict(fields)),
            extra_values={"user_email": user.email} if user is not None else None,
        )
    except MissingHeaderValueError:
        return
    # No stored connection: a refusal must not mark a saved key.
    credentials = CallCredentials(
        integration_id=integration.id,
        auth_method=integration.auth_method,
        connection_id=None,
        connection_user_id=None,
        headers=headers,
    )
    try:
        result = _run_action(
            user, integration, safe[0], credentials, len(actions), db_session
        )
    except Exception as error:
        logger.warning(
            "Could not check the key of integration %s: %s", integration.id, error
        )
        return
    if result.outcome == "failed" and result.status_code == 401:
        raise OnyxError(
            OnyxErrorCode.CREDENTIAL_INVALID,
            f"{integration.name} refused the key. Check it and try again.",
        )


def _not_testable(actions: list[IntegrationAction], action_id: int) -> str:
    action = next((a for a in actions if a.id == action_id), None)
    if action is not None and not action.available:
        return "This action is not available now."
    if action is not None and action.read_only is not True:
        return "Onyx can test only read-only actions."
    return "Onyx can test only actions that need no input."
