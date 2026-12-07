import json
import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

from mcp.types import ElicitResult
from pydantic import JsonValue, TypeAdapter

from onyx.agents.tool_execution import UNAVAILABLE_CALL_MESSAGE
from onyx.agents.tools import (
    NestedInputAnswer,
    PendingToolInput,
    ToolInvocation,
    ToolProgress,
)
from onyx.db.enums import MCPTransport, QuestionAnsweredVia, QuestionOutcome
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
from onyx.llm.models import ToolDefinition, ToolResult
from onyx.server.features.mcp.client import (
    call_mcp_tool,
    has_auth_rejection_response,
    has_unauthorized_response,
    http_status,
    is_unreachable_error,
)
from onyx.server.features.mcp.models import (
    DENYLISTED_MCP_HEADERS,
    MCPCallProgress,
    MCPInputRequired,
    MCPServerConnection,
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
    ElicitationUnsupported,
    elicit_results,
    elicitation_questions,
)
from onyx.tools.tool_implementations.mcp.models import MCPCallContinuation
from onyx.tools.tool_implementations.mcp.results import (
    output_schema_error,
    program_call_result,
    result_view,
)
from onyx.tools.tool_implementations.question.models import (
    QuestionToolDetails,
    ToolQuestion,
    connected,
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

# How many times one call can ask the user for input before it fails.
MAX_ELICITATION_ROUNDS = 10
# Progress notifications closer together than this are dropped, except the
# first one that reaches the total.
_PROGRESS_INTERVAL_SECONDS = 0.25
# A server's progress message is cut to this length before the chat shows it.
MAX_PROGRESS_MESSAGE_CHARS = 500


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


class MCPTool(Tool):
    """One tool of an MCP server integration. A call sends the credential
    that construction resolved, and resolves it again when its token is near
    expiry or ``oauth_server`` is set. ``oauth_server`` lets the MCP SDK
    refresh an OAuth2 token during the call."""

    counts_as_action_call = True

    rank = ToolRank.INTEGRATION

    def __init__(
        self,
        *,
        integration_id: int,
        integration_name: str,
        namespace_description: str | None,
        server_url: str,
        transport: MCPTransport | None,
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
    ) -> None:
        self.approval = approval
        # Media in a result become files that the readers of this chat can open.
        self._chat_session_id = chat_session_id
        self.integration_action = IntegrationActionRef(
            integration_id=integration_id, action=tool_name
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
        self.resume_with_input = self._resume_with_input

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

    def _run(
        self, invocation: ToolInvocation, context: ToolContext
    ) -> ToolResult | PendingToolInput:
        return self._call(
            invocation, context, input_responses=None, request_state=None, rounds=0
        )

    def _resume_with_input(
        self,
        invocation: ToolInvocation,
        context: ToolContext,
        answers: list[NestedInputAnswer],
    ) -> ToolResult | PendingToolInput:
        """Continue a call that waited for the user: send the user's answers
        to the server's elicitation with the server's state. A wait for a
        reconnect after the user answered sends the saved answers once the
        user connected. A request that a Stop cancelled, whose row is gone, or
        that the user did not connect for, ends the call with that answer's
        result."""
        if len(answers) != 1:
            raise ValueError("Bug: an MCP call waits on one request")
        pending = answers[0].request.request
        answer = answers[0].answer
        details = answer.result.details if answer.result is not None else None
        if (
            pending.continuation is None
            or pending.display_arguments is None
            or not isinstance(details, QuestionToolDetails)
            or details.outcome != QuestionOutcome.ANSWERED
        ):
            return answer.result or ToolResult(
                content=UNAVAILABLE_CALL_MESSAGE, is_error=True
            )
        continuation = MCPCallContinuation.model_validate(pending.continuation)
        if continuation.responses is not None:
            # The answers waited for the user to connect again.
            if details.answered_via != QuestionAnsweredVia.CARD or not connected(
                details.answers
            ):
                result = answer.result or ToolResult(
                    content=UNAVAILABLE_CALL_MESSAGE, is_error=True
                )
                if continuation.typed_message is None:
                    return result
                return self._with_typed_message(result, continuation.typed_message)
            responses = {
                key: ElicitResult.model_validate(value)
                for key, value in continuation.responses.items()
            }
            typed_message = continuation.typed_message
        else:
            questions = TypeAdapter(list[ToolQuestion]).validate_python(
                pending.display_arguments["questions"]
            )
            typed = details.answered_via == QuestionAnsweredVia.MESSAGE
            # A message typed in the chat answers no form: each is cancelled.
            responses = elicit_results(questions, None if typed else details.answers)
            typed_message = (details.message or "") if typed else None
        outcome = self._call(
            invocation,
            context,
            input_responses=responses,
            request_state=continuation.request_state,
            # The user answered in the chat, so the call does not ask again:
            # the model reads the message now.
            rounds=MAX_ELICITATION_ROUNDS
            if typed_message is not None
            else continuation.rounds,
        )
        if isinstance(outcome, PendingToolInput):
            if outcome.continuation is not None:
                return outcome
            # The server rejected the sign-in, and the call waits for the user
            # to connect again: the answers wait with it.
            return outcome.model_copy(
                update={
                    "continuation": continuation.model_copy(
                        update={
                            "responses": {
                                key: result.model_dump(
                                    mode="json", by_alias=True, exclude_none=True
                                )
                                for key, result in responses.items()
                            },
                            "typed_message": typed_message,
                        }
                    ).model_dump(mode="json")
                }
            )
        if typed_message is None:
            return outcome
        return self._with_typed_message(outcome, typed_message)

    def _with_typed_message(
        self, outcome: ToolResult, typed_message: str
    ) -> ToolResult:
        """The model reads what the user typed after the call's result."""
        note = (
            "The user did not answer the request of "
            f"{self._integration_name} and wrote in the chat instead: "
            f"{typed_message}"
        )
        return outcome.model_copy(update={"content": f"{outcome.content}\n\n{note}"})

    def _ask_user(
        self,
        invocation: ToolInvocation,
        context: ToolContext,
        required: MCPInputRequired,
        rounds: int,
    ) -> ToolResult | PendingToolInput:
        """Make the call wait for the user to answer the server's
        elicitations on the card. A request that the card cannot show is
        declined, and the model reads why."""
        if context.ask_user is None:
            raise ValueError("Bug: elicitation is offered only where a user can answer")
        if rounds >= MAX_ELICITATION_ROUNDS:
            return self._error_result(
                f"{self._integration_name} asked for the user's input again, "
                "and Onyx does not ask the user more times in one call"
            )
        try:
            questions = elicitation_questions(
                self._integration_id, self._integration_name, required
            )
        except ElicitationUnsupported as error:
            outcome = self._call(
                invocation,
                context,
                input_responses={
                    key: ElicitResult(action="decline") for key in required.elicitations
                },
                request_state=required.request_state,
                rounds=MAX_ELICITATION_ROUNDS,
            )
            if not isinstance(outcome, ToolResult):
                return outcome
            note = (
                f"{self._integration_name} asked the user for input that Onyx "
                f"cannot show ({error}), so Onyx declined the request."
            )
            return outcome.model_copy(
                update={"content": f"{outcome.content}\n\n{note}"}
            )
        pending = context.ask_user(
            invocation.call_id, self._integration_name, questions
        )
        return pending.model_copy(
            update={
                "app_name": self._integration_name,
                "continuation": MCPCallContinuation(
                    request_state=required.request_state, rounds=rounds + 1
                ).model_dump(mode="json"),
            }
        )

    @staticmethod
    def _progress_forwarder(
        invocation: ToolInvocation,
    ) -> tuple[Callable[[MCPCallProgress], None], Callable[[], None]]:
        """A progress callback that shows the server's notifications on the
        call's step, at most one per interval, and a function that stops it
        once the call ends."""
        last_sent = [0.0]
        closed = [False]
        done_sent = [False]

        def forward(progress: MCPCallProgress) -> None:
            now = time.monotonic()
            done = progress.total is not None and progress.progress >= progress.total
            first_done = done and not done_sent[0]
            if closed[0] or (
                not first_done and now - last_sent[0] < _PROGRESS_INTERVAL_SECONDS
            ):
                return
            last_sent[0] = now
            done_sent[0] = done_sent[0] or done
            if progress.message is not None:
                progress = progress.model_copy(
                    update={"message": progress.message[:MAX_PROGRESS_MESSAGE_CHARS]}
                )
            try:
                invocation.update(ToolProgress(details=progress))
            except AgentCancelled:
                # The call stops at its next cancellation check.
                closed[0] = True

        def close() -> None:
            closed[0] = True

        return forward, close

    def _call(
        self,
        invocation: ToolInvocation,
        context: ToolContext,
        *,
        input_responses: dict[str, ElicitResult] | None,
        request_state: str | None,
        rounds: int,
    ) -> ToolResult | PendingToolInput:
        """Check credentials, call the server, and report tool or authentication errors."""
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
            # The OAuth provider sends the stored token, which can be newer
            # than the construction credential.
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

            # Only a user who can answer on the card is offered elicitation;
            # a program's call cannot wait on one.
            offer_elicitation = (
                context.ask_user is not None and not context.program_call
            )
            forward, close = self._progress_forwarder(invocation)
            try:
                tool_result = call_mcp_tool(
                    self._server_url,
                    self._mcp_tool_name,
                    invocation.arguments,
                    connection_headers=headers,
                    transport=self._transport or MCPTransport.STREAMABLE_HTTP,
                    auth=auth,
                    cancellation=invocation.cancellation,
                    offer_elicitation=offer_elicitation,
                    input_responses=input_responses,
                    request_state=request_state,
                    on_progress=None if context.program_call else forward,
                )
            finally:
                close()
            if isinstance(tool_result, MCPInputRequired):
                # This exchange asked for input; a declined follow-up call
                # records its own outcome.
                outcome = MCPToolCallStatus.INPUT_REQUIRED
                return self._ask_user(invocation, context, tool_result, rounds)

            call_result = program_call_result(tool_result)
            view = result_view(
                tool_result,
                tool_name=self._mcp_tool_name,
                chat_session_id=self._chat_session_id,
                output_schema=self._output_schema,
            )
            if tool_result.is_error:
                # A server-reported tool failure does not reject its credentials.
                logger.info("MCP tool '%s' reported an error", self._name)
                message = (
                    view.payload["tool_result"]
                    if view.payload.keys() == {"tool_result"}
                    else view.payload
                )
                return self._error_result(message, call_result, view.files)

            schema_error = output_schema_error(tool_result, self._output_schema)
            if schema_error is not None:
                logger.info("MCP tool '%s' result failed its schema", self._name)
                message = (
                    f"{self._integration_name} returned an invalid result for "
                    f"{self._mcp_tool_name}. {schema_error}"
                )
                # A program reads the failure the way it reads a server's own.
                program_content = call_result.get("content")
                return self._error_result(
                    {"message": message, "result": view.payload},
                    {
                        **call_result,
                        "isError": True,
                        "content": [
                            {"type": "text", "text": message},
                            *(
                                program_content
                                if isinstance(program_content, list)
                                else []
                            ),
                        ],
                    },
                    view.files,
                )

            logger.info("MCP tool '%s' executed successfully", self._name)
            response = ToolResult(
                details=CustomToolCallSummary(
                    tool_name=self._name,
                    integration_id=self._integration_id,
                    response_type="json",
                    tool_result=view.payload,
                    call_result=call_result,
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
