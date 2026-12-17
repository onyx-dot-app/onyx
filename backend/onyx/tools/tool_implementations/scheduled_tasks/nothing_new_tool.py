from uuid import UUID

from pydantic import BaseModel

from onyx.agents.tools import ToolInvocation
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.scheduled_task import chat_run_in_flight, record_nothing_new
from onyx.llm.models import ToolDefinition, ToolResult
from onyx.tools.interface import (
    Tool,
    parse_tool_arguments,
    tool_definition_from_arguments,
)
from onyx.tools.models import (
    CodeModeExposure,
    CustomToolCallSummary,
    ToolCallException,
    ToolContext,
)
from onyx.tools.ordering import ToolRank


class NothingNewArguments(BaseModel):
    pass


class NothingNewTool(Tool):
    id = None
    rank = ToolRank.SCHEDULED_TASKS
    name = "report_nothing_new"
    display_name = "Nothing new"
    description = (
        "This chat is a scheduled run of the user's automation. Call this when "
        "the automation's prompt asks to hear only about something new or about "
        "a condition, and this run found nothing to report. The run then ends "
        "as Nothing new and the user gets no notification. Do not call it when "
        "you found something or could not do the work."
    )
    # Every turn of a run's chat gets it, so it is fixed for the chat.
    code_mode_exposure = CodeModeExposure.IMMEDIATE
    root_agent_only = True

    def __init__(self, chat_session_id: UUID, response_id: int) -> None:
        self.chat_session_id = chat_session_id
        self.response_id = response_id

    def tool_definition(self) -> ToolDefinition:
        return tool_definition_from_arguments(
            self.name, self.description, NothingNewArguments
        )

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        parse_tool_arguments(NothingNewArguments, invocation.arguments)
        with get_session_with_current_tenant() as db_session:
            if not chat_run_in_flight(db_session, self.chat_session_id):
                raise ToolCallException(
                    f"No run in progress in chat {self.chat_session_id}",
                    "The run of this chat has ended. Answer the user as usual.",
                )
        record_nothing_new(self.chat_session_id, self.response_id)
        return ToolResult(
            content="Recorded. End with one short sentence that says what you checked.",
            details=CustomToolCallSummary(
                tool_name=self.name, response_type="json", tool_result={}
            ),
        )
