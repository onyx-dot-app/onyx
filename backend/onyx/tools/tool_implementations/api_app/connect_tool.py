"""The one chat tool of an integration that the user has not connected, and
the wait of a call that needs the user to connect."""

from onyx.agents.tools import PendingToolInput, ToolInvocation
from onyx.db.enums import IntegrationAuthMethod
from onyx.integrations.connection_models import ConnectionState
from onyx.integrations.connections import ConnectionProblem
from onyx.llm.models import ToolDefinition, ToolResult
from onyx.tools.interface import Tool
from onyx.tools.models import (
    CodeModeExposure,
    ToolContext,
)
from onyx.tools.ordering import ToolRank
from onyx.tools.tool_implementations.http_request import failed_tool_result
from onyx.tools.tool_name import model_tool_name


def ask_to_connect_or(
    failure: ToolResult,
    *,
    context: ToolContext,
    call_id: str,
    integration_id: int,
    integration_name: str,
    user_can_connect: bool,
    task_run: bool = False,
    needs_admin: bool = False,
) -> ToolResult | PendingToolInput:
    """Make the call wait for the user to connect the integration, or give
    `failure` where no user can answer: a run with no person, a subagent, or
    a program's call, which cannot wait on a card. A scheduled run also
    waits for a fix that only an admin can make, so its later fires skip
    instead of running without the integration. A sign-in of the user's own
    that the card cannot make, such as an expired Onyx login, fails with its
    repair instruction."""
    if (
        not (user_can_connect or (task_run and needs_admin))
        or context.ask_to_connect is None
        or context.program_call
    ):
        return failure
    return context.ask_to_connect(
        call_id, integration_id, integration_name, needs_admin
    )


def card_can_connect(auth_method: IntegrationAuthMethod | None) -> bool:
    """Whether the user signs in to the integration from its card: with an
    OAuth sign-in or an API key. Any other sign-in has no connect action."""
    return auth_method in (IntegrationAuthMethod.OAUTH2, IntegrationAuthMethod.API_KEY)


class AppConnectTool(Tool):
    """The one tool of an integration that the user can use on the agent and
    has no usable sign-in for. A call waits for the user to connect, or where
    it cannot wait, fails with a reason and the chat shows the sign-in card."""

    rank = ToolRank.INTEGRATION

    def __init__(
        self,
        *,
        integration_id: int,
        integration_name: str,
        problem: ConnectionProblem,
        shared: bool,
        auth_method: IntegrationAuthMethod | None,
        task_run: bool = False,
    ) -> None:
        self._task_run = task_run
        self._integration_id = integration_id
        self._integration_name = integration_name
        # Only an admin can fix a shared sign-in.
        self._needs_admin = shared or problem.code is ConnectionState.NOT_SET_UP
        self._user_can_connect = not self._needs_admin and card_can_connect(auth_method)
        self._reason = problem.reason
        self.model_name_source = (
            integration_name,
            "connect",
            f"connect:{integration_id}",
        )
        self._name = model_tool_name(integration_name, "connect")

    @property
    def id(self) -> int | None:
        return None

    @property
    def user_can_connect(self) -> bool:
        """Whether the user can make the sign-in from the connect card."""
        return self._user_can_connect

    @property
    def code_mode_exposure(self) -> CodeModeExposure:
        # A program's call cannot wait on a card, so the call that asks the
        # user to connect is the model's own.
        return (
            CodeModeExposure.DIRECT
            if self._user_can_connect or self._task_run
            else CodeModeExposure.DEFERRED
        )

    @property
    def name(self) -> str:
        return self._name

    def rename(self, name: str) -> None:
        self._name = name

    @property
    def description(self) -> str:
        return (
            f"{self._integration_name} is available to the user but is not "
            "connected, so you have no other tool for it. Call this tool when "
            f"the user asks for something that needs {self._integration_name}: "
            "it asks the user to connect and waits for the answer."
        )

    @property
    def display_name(self) -> str:
        return self._integration_name

    def tool_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self._name,
            description=self.description,
            parameters={"type": "object", "properties": {}},
        )

    def _run(
        self, invocation: ToolInvocation, context: ToolContext
    ) -> ToolResult | PendingToolInput:
        message = (
            f"{self._integration_name} is not connected. The user now sees a "
            "card to connect it. Tell the user to connect and then to send the "
            "request again. Do not call this tool again in this response."
            if self._user_can_connect
            else f"{self._integration_name} cannot sign in: {self._reason} "
            + (
                "Tell the user that an admin must fix its sign-in."
                if self._needs_admin
                else "Tell the user what to do, then to send the request again."
            )
        )
        return ask_to_connect_or(
            failed_tool_result(
                tool_name=self._name,
                integration_id=self._integration_id,
                message=message,
                is_auth_error=self._user_can_connect,
            ),
            context=context,
            call_id=invocation.call_id,
            integration_id=self._integration_id,
            integration_name=self._integration_name,
            user_can_connect=self._user_can_connect,
            task_run=self._task_run,
            needs_admin=self._needs_admin,
        )
