import hashlib
import json
import time
from typing import Any
from uuid import UUID

from mcp.types import (
    ElicitRequest,
    ElicitRequestFormParams,
    ElicitResult,
    InputRequiredResult,
    InputResponses,
)
from pydantic import JsonValue

from onyx.agents.tool_execution import UNAVAILABLE_CALL_MESSAGE
from onyx.agents.tools import (
    NestedInputAnswer,
    NestedInputWait,
    PendingToolInput,
    ToolInvocation,
    ToolOutcome,
)
from onyx.chat.tool_approvals import action_now_blocked, disabled_result
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import MCPTransport
from onyx.integrations.call_credentials import (
    credentials_near_expiry,
    mark_credential_rejected,
    mcp_oauth_provider,
    resolve_fresh_call_credentials,
)
from onyx.integrations.connection_models import ConnectionState
from onyx.integrations.connections import ConnectionProblem
from onyx.integrations.models import CallCredentials
from onyx.llm.cancellation import AgentCancelled
from onyx.llm.models import ToolCall, ToolDefinition, ToolResult
from onyx.server.features.mcp.client import (
    call_mcp_tool,
    has_auth_rejection_response,
    has_unauthorized_response,
    http_status,
    is_unreachable_error,
)
from onyx.server.features.mcp.models import (
    DENYLISTED_MCP_HEADERS,
    ONYX_MCP_META_KEY,
    MCPServerConnection,
    OnyxChatMeta,
    merge_mcp_headers,
)
from onyx.server.features.mcp.oauth import MCPReauthenticationRequired
from onyx.server.metrics.mcp_client import record_mcp_client_tool_outcome
from onyx.server.metrics.mcp_common import MCPToolCallStatus
from onyx.tools.interface import Tool
from onyx.tools.models import (
    CUSTOM_TOOL_ERROR_RESPONSE_TYPE,
    CodeModeExposure,
    CodeModeFunctionName,
    CodeModeResultKind,
    CodeModeResultSpec,
    CustomToolCallSummary,
    IntegrationActionRef,
    ToolApprovalScope,
    ToolContext,
    ToolResultFile,
)
from onyx.tools.ordering import ToolRank
from onyx.tools.tool_implementations.api_app.connect_tool import (
    ask_to_connect_or,
    card_can_connect,
)
from onyx.tools.tool_implementations.http_request import failed_tool_result
from onyx.tools.tool_implementations.mcp.elicitation import (
    MAX_ELICITATION_ROUNDS,
    elicitation_content,
    elicitation_questions,
)
from onyx.tools.tool_implementations.mcp.results import result_view
from onyx.tools.tool_implementations.question.models import (
    FormRequest,
    QuestionToolDetails,
    SavedElicitation,
)
from onyx.tools.tool_name import normalize_external_tool_name, sanitize_tool_name
from onyx.utils.fleet_query_telemetry import CURRENT_QUERY_OBSERVATION
from onyx.utils.logger import setup_logger

logger = setup_logger()

_AUTH_ERROR_INDICATORS = (
    "401",
    "unauthorized",
    "authentication",
    "forbidden",
    "access denied",
    "invalid token",
    "invalid api key",
    "invalid credentials",
    "please reconnect to the server",
)


def _normalize_parameters_schema(schema: dict[str, Any] | None) -> dict[str, Any]:
    # Azure OpenAI rejects object schemas that omit `properties` with
    # "object schema missing properties". MCP servers (e.g. AWS Knowledge MCP's
    # aws___list_regions) may legally return `{"type": "object"}` with no
    # properties for zero-arg tools, so seed `properties: {}` ourselves.
    if not schema:
        return {"type": "object", "properties": {}}
    if schema.get("type", "object") == "object" and "properties" not in schema:
        return {**schema, "type": "object", "properties": {}}
    return schema


def _arguments_digest(arguments: dict[str, Any]) -> str:
    """The sha256 of the arguments that a server gets, which a saved form
    keeps."""
    return hashlib.sha256(json.dumps(arguments, sort_keys=True).encode()).hexdigest()


class MCPTool(Tool):
    """One tool of an MCP server integration. A call sends the credential
    that construction resolved, and resolves it again when its token is near
    expiry or ``oauth_server`` is set. ``oauth_server`` lets the MCP SDK
    refresh an OAuth2 token during the call.

    A server can answer a call with a form for the user (MCP elicitation).
    The call asks the user (`ToolInvocation.input_requests`) and waits; the answer
    continues the call (`resume_with_input`), which sends the same call
    again with the answer and the server's request state."""

    counts_as_action_call = True

    rank = ToolRank.INTEGRATION

    integration_action: IntegrationActionRef

    def __init__(
        self,
        *,
        integration_id: int,
        integration_name: str,
        namespace_description: str | None,
        server_url: str,
        transport: MCPTransport | None,
        action_id: int,
        tool_name: str,
        tool_description: str,
        tool_definition: dict[str, Any],
        acting_user_id: UUID | None,
        display_name: str | None = None,
        credentials: CallCredentials,
        oauth_server: MCPServerConnection | None = None,
        output_schema: dict[str, JsonValue] | None = None,
        additional_headers: dict[str, str] | None = None,
        approval: ToolApprovalScope | None = None,
        chat_session_id: UUID | None = None,
        chat_meta: OnyxChatMeta | None = None,
    ) -> None:
        """`chat_meta`: the chat's values to send in the MCP _meta of each
        call, for a server with `sends_chat_file_ids`."""
        self.approval = approval
        self.resume_with_input = self._resume_with_input
        # Media in a result become files that the readers of this chat can open.
        self._chat_session_id = chat_session_id
        self._meta: dict[str, JsonValue] | None = (
            None
            if chat_meta is None
            else {ONYX_MCP_META_KEY: chat_meta.model_dump(mode="json")}
        )
        self.integration_action = IntegrationActionRef(
            integration_id=integration_id, action_id=action_id, key=tool_name
        )
        self._integration_id = integration_id
        self._integration_name = integration_name
        self._namespace_description = namespace_description
        self._server_url = server_url
        self._transport = transport
        self._acting_user_id = acting_user_id
        self._credentials = credentials
        self._oauth_server = oauth_server
        self._additional_headers = additional_headers or {}
        self._awaits_reconnect = False

        self._mcp_tool_name = tool_name
        self._name = normalize_external_tool_name(
            self.code_mode_function_name.qualified
        )
        self._tool_definition = tool_definition
        self._output_schema = output_schema
        self._description = tool_description
        self._display_name = display_name or tool_name

    @property
    def id(self) -> int | None:
        return None

    @property
    def code_mode_exposure(self) -> CodeModeExposure:
        return CodeModeExposure.DEFERRED

    @property
    def name(self) -> str:
        return self._name

    @property
    def description(self) -> str:
        return self._description

    @property
    def display_name(self) -> str:
        return self._display_name

    @property
    def code_mode_function_name(self) -> CodeModeFunctionName:
        return CodeModeFunctionName(
            name=self._mcp_tool_name,
            namespace=f"mcp__{self._integration_id}__{sanitize_tool_name(self._integration_name)}",
            namespace_description=self._namespace_description,
        )

    @property
    def code_mode_result(self) -> CodeModeResultSpec:
        return CodeModeResultSpec(
            kind=CodeModeResultKind.MCP,
            output_schema=self._output_schema,
            returns="The server's CallToolResult: `content`, a list of MCP content "
            'blocks such as `{"type": "text", "text": "..."}`; `structuredContent` '
            "when the server sends it; and `isError: True` when the tool failed. A "
            "failed tool returns its result and does not raise, so check `isError`.",
        )

    def tool_definition(self) -> ToolDefinition:
        """Return the tool definition from the MCP server"""
        return ToolDefinition(
            name=self._name,
            description=self._description,
            parameters=_normalize_parameters_schema(self._tool_definition),
        )

    def _error_result(
        self,
        message: JsonValue,
        call_result: dict[str, JsonValue] | None = None,
        files: list[ToolResultFile] | None = None,
    ) -> ToolResult:
        error_result = {"error": message}
        return ToolResult(
            details=CustomToolCallSummary(
                tool_name=self._name,
                integration_id=self._integration_id,
                response_type=CUSTOM_TOOL_ERROR_RESPONSE_TYPE,
                tool_result=error_result,
                call_result=call_result,
                files=files or None,
            ),
            content=json.dumps(error_result),
            is_error=True,
        )

    def _sign_in_failed(
        self, failure: ToolResult, invocation: ToolInvocation, context: ToolContext
    ) -> ToolResult | PendingToolInput:
        """A call that could not sign in waits for the user to connect again,
        when the sign-in is the user's own."""
        outcome = ask_to_connect_or(
            failure,
            context=context,
            call_id=invocation.call_id,
            integration_id=self._integration_id,
            integration_name=self._integration_name,
            user_can_connect=self._credentials.connection_user_id is not None
            and card_can_connect(self._credentials.auth_method),
        )
        # A run that takes the answer without a park keeps this tool, so its
        # next call reads the user's new sign-in.
        self._awaits_reconnect = outcome is not failure
        return outcome

    def _resume_with_input(
        self,
        invocation: ToolInvocation,
        context: ToolContext,
        answers: list[NestedInputAnswer],
    ) -> ToolOutcome:
        """Continue a call whose server asked for a form: send the user's
        reply. A Stop, or a message that the user typed in place of the form,
        sends nothing, and the action does not run. An answer to the form of
        another tool, such as one whose name this tool now has, sends nothing
        either, and neither does an action that the current policies block,
        as its approval would not let it run."""
        answer = answers[0].answer.result
        details = answer.details if answer is not None else None
        reply = (
            details.elicitation if isinstance(details, QuestionToolDetails) else None
        )
        if reply is None:
            said = (
                f"The user answered in the chat in place of the form of "
                f"{self._integration_name}. The user wrote: {details.message}"
                if isinstance(details, QuestionToolDetails)
                and details.message is not None
                else answer.content
                if answer is not None
                else ""
            )
            return self._error_result(
                f"{said} The action of {self._integration_name} did not run.".strip()
            )
        if (reply.form.integration_id, reply.form.integration_action_id) != (
            self._integration_id,
            self.integration_action.action_id,
        ):
            return ToolResult(content=UNAVAILABLE_CALL_MESSAGE, is_error=True)
        if self._acting_user_id is not None and self._chat_session_id is not None:
            with get_session_with_current_tenant() as db_session:
                blocked = action_now_blocked(
                    db_session,
                    scope=ToolApprovalScope(
                        integration_id=self._integration_id,
                        integration_action_id=self.integration_action.action_id,
                    ),
                    user_id=self._acting_user_id,
                    chat_session_id=self._chat_session_id,
                )
            if blocked:
                return disabled_result(self._display_name)
        content: dict[str, JsonValue] | None = None
        if reply.action == "accept":
            try:
                content = elicitation_content(reply.form, reply.answers)
            except ValueError as error:
                return self._error_result(
                    f"The answer does not fit the form of {self._integration_name}: "
                    f"{error}. The action did not run."
                )
        return self._run(
            invocation,
            context,
            reply.form,
            ElicitResult(action=reply.action, content=content),
        )

    def _ask_form(
        self,
        invocation: ToolInvocation,
        required: InputRequiredResult,
        form_round: int,
        arguments_digest: str,
    ) -> ToolOutcome:
        """Show the form that the server returned, or fail the call where no
        one can answer it."""
        requests = list((required.input_requests or {}).items())
        if len(requests) > 1:
            return self._error_result(
                f"{self._integration_name} asked for {len(requests)} inputs at once, "
                "and Onyx shows one form for each call. The action did not run."
            )
        key, request = requests[0] if requests else ("", None)
        params = request.params if isinstance(request, ElicitRequest) else None
        if not isinstance(params, ElicitRequestFormParams):
            return self._error_result(
                f"{self._integration_name} asked for input that Onyx cannot show. "
                "The action did not run."
            )
        if form_round > MAX_ELICITATION_ROUNDS:
            return self._error_result(
                f"{self._integration_name} asked for input more than "
                f"{MAX_ELICITATION_ROUNDS} times. The action did not run."
            )
        asks = invocation.input_requests
        if asks is None:
            return self._error_result(
                f"{self._integration_name} asks the user for input, and no one can "
                "answer in this run. The action did not run."
            )
        try:
            form = SavedElicitation(
                server_name=self._integration_name,
                integration_id=self._integration_id,
                integration_action_id=self.integration_action.action_id,
                message=params.message,
                request_key=key,
                request_state=required.request_state,
                requested_schema=params.requested_schema,
                round=form_round,
                arguments_digest=arguments_digest,
            )
            questions = elicitation_questions(form)
        except ValueError as error:
            return self._error_result(
                f"{self._integration_name} asked for input that Onyx cannot show: "
                f"{error}. The action did not run."
            )
        opened = asks.ask(
            FormRequest(questions=questions, form=form),
            nested_call=ToolCall(
                id=invocation.call_id, name=self._name, arguments=invocation.arguments
            )
            if invocation.in_program
            else None,
            arguments_prepared=invocation.arguments_prepared,
        )
        if isinstance(opened, ToolResult):
            return opened
        return NestedInputWait(requests=[opened])

    def _run(
        self,
        invocation: ToolInvocation,
        context: ToolContext,
        form: SavedElicitation | None = None,
        reply: ElicitResult | None = None,
    ) -> ToolOutcome:
        """Check credentials, call the server, and report tool or authentication
        errors. `reply` answers `form`, which the server returned for the
        call."""
        _start = time.monotonic()
        _server = self._integration_name
        outcome = MCPToolCallStatus.ERROR
        credentials: CallCredentials | None = None
        try:
            request_headers = {
                name: value
                for name, value in self._additional_headers.items()
                if name.lower() not in DENYLISTED_MCP_HEADERS
            }
            if denylisted := sorted(
                set(self._additional_headers) - set(request_headers)
            ):
                logger.warning(
                    "MCP tool '%s' received denylisted headers that were filtered: %s",
                    self._name,
                    denylisted,
                )
            if (
                self._oauth_server is not None
                or self._awaits_reconnect
                or credentials_near_expiry(self._credentials)
            ):
                resolved = resolve_fresh_call_credentials(
                    self._credentials, self._acting_user_id
                )
                if isinstance(resolved, ConnectionProblem):
                    logger.warning(
                        "MCP tool '%s' cannot authenticate: %s",
                        self._name,
                        resolved.code.value,
                    )
                    outcome = MCPToolCallStatus.AUTH_ERROR
                    failure = failed_tool_result(
                        tool_name=self._name,
                        integration_id=self._integration_id,
                        message=f"The {self._name} tool from "
                        f"{self._integration_name} cannot run: {resolved.reason}",
                        is_auth_error=True,
                    )
                    # A sign-in that is not set up needs an admin, not the user.
                    if resolved.code is ConnectionState.NOT_SET_UP:
                        return failure
                    return self._sign_in_failed(failure, invocation, context)
                self._credentials = resolved
                self._awaits_reconnect = False
            credentials = self._credentials
            headers = merge_mcp_headers(request_headers, credentials.headers)
            auth = (
                mcp_oauth_provider(self._oauth_server, credentials)
                if self._oauth_server is not None
                else None
            )

            arguments = invocation.arguments
            if (
                form is not None
                and _arguments_digest(arguments) != form.arguments_digest
            ):
                return self._error_result(
                    f"The arguments of the call changed while the form of "
                    f"{self._integration_name} waited. The action did not run."
                )

            input_responses: InputResponses | None = (
                {form.request_key: reply}
                if form is not None and reply is not None
                else None
            )
            tool_result = call_mcp_tool(
                self._server_url,
                self._mcp_tool_name,
                arguments,
                connection_headers=headers,
                transport=self._transport or MCPTransport.STREAMABLE_HTTP,
                auth=auth,
                cancellation=invocation.cancellation,
                meta=self._meta,
                input_responses=input_responses,
                request_state=form.request_state if form is not None else None,
            )
            if isinstance(tool_result, InputRequiredResult):
                outcome = MCPToolCallStatus.INPUT_REQUIRED
                return self._ask_form(
                    invocation,
                    tool_result,
                    form.round + 1 if form is not None else 1,
                    # A resumed call checked that its arguments are the same.
                    form.arguments_digest
                    if form is not None
                    else _arguments_digest(arguments),
                )

            view = result_view(
                tool_result,
                tool_name=self._mcp_tool_name,
                chat_session_id=self._chat_session_id,
                output_schema=self._output_schema,
            )
            if tool_result.is_error:
                logger.info("MCP tool '%s' reported an error", self._name)
                message = (
                    view.payload["tool_result"]
                    if view.payload.keys() == {"tool_result"}
                    else view.payload
                )
                return self._error_result(message, view.call_result, view.files)

            logger.info("MCP tool '%s' executed successfully", self._name)
            response = ToolResult(
                details=CustomToolCallSummary(
                    tool_name=self._name,
                    integration_id=self._integration_id,
                    response_type="json",
                    tool_result=view.payload,
                    call_result=view.call_result,
                    files=view.files or None,
                ),
                content=json.dumps(view.payload),
            )
            outcome = MCPToolCallStatus.SUCCESS
            return response

        except AgentCancelled:
            outcome = MCPToolCallStatus.CANCELLED
            raise
        except Exception as e:
            status_code = http_status(e)
            rejected_token_fingerprint = (
                e.rejected_token_fingerprint
                if isinstance(e, MCPReauthenticationRequired)
                else None
            )
            # Only a sign-in that is now marked rejected can be fixed by the
            # user's reconnect, so only that failure waits for one.
            rejected = False
            if credentials is not None and (
                has_unauthorized_response(e) or rejected_token_fingerprint is not None
            ):
                try:
                    rejected = mark_credential_rejected(
                        credentials,
                        rejected_token_fingerprint=rejected_token_fingerprint,
                    )
                except Exception:
                    logger.exception("Could not record rejected MCP credentials")
            error_str = str(e).lower()
            logger.error("Failed to execute MCP tool '%s': %s", self._name, e)

            # The text check is only for errors without a status: an HTTP
            # error's text holds its URL, which can contain "authentication".
            is_auth_error = (
                has_auth_rejection_response(e)
                or isinstance(e, MCPReauthenticationRequired)
                or (
                    status_code is None
                    and not is_unreachable_error(e)
                    and any(
                        indicator in error_str for indicator in _AUTH_ERROR_INDICATORS
                    )
                )
            )

            if is_auth_error:
                outcome = MCPToolCallStatus.AUTH_ERROR
                failure = failed_tool_result(
                    tool_name=self._name,
                    integration_id=self._integration_id,
                    message=f"Authentication failed for the {self._name} tool "
                    f"from {self._integration_name}. Reconnect "
                    f"{self._integration_name} in Customize > Integrations. "
                    f"Original error: {e}",
                    status_code=status_code,
                    is_auth_error=True,
                )
                if not rejected:
                    return failure
                return self._sign_in_failed(failure, invocation, context)
            if is_unreachable_error(e):
                return failed_tool_result(
                    tool_name=self._name,
                    integration_id=self._integration_id,
                    message=f"The {self._name} tool could not reach "
                    f"{self._integration_name}: {e}",
                    is_unreachable=True,
                )
            if status_code is not None:
                return failed_tool_result(
                    tool_name=self._name,
                    integration_id=self._integration_id,
                    message=f"The {self._name} tool from {self._integration_name} "
                    f"failed with HTTP {status_code}: {e}",
                    status_code=status_code,
                )
            return self._error_result(f"Tool execution failed: {e}")
        finally:
            record_mcp_client_tool_outcome(
                server_name=_server,
                tool_name=self._name,
                start_time=_start,
                status=outcome,
            )
            if outcome == MCPToolCallStatus.AUTH_ERROR and (
                observation := CURRENT_QUERY_OBSERVATION.get()
            ):
                observation.mcp_auth_failed()
