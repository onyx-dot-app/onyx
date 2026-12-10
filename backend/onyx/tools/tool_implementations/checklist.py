from onyx.agents.tools import ToolInvocation
from onyx.chat.goal_models import WorkChecklist
from onyx.llm.models import ToolDefinition, ToolResult
from onyx.tools.interface import (
    Tool,
    parse_tool_arguments,
    tool_definition_from_arguments,
)
from onyx.tools.models import (
    CodeModeExposure,
    CustomToolCallSummary,
    ToolContext,
)
from onyx.tools.ordering import ToolRank


class UpdatePlanTool(Tool):
    rank = ToolRank.CHECKLIST
    id = None
    name = "update_plan"
    display_name = "Update checklist"
    code_mode_exposure = CodeModeExposure.DEFERRED
    description = (
        "Replace the work checklist with the current ordered steps and their statuses."
    )

    def tool_definition(self) -> ToolDefinition:
        return tool_definition_from_arguments(
            self.name, self.description, WorkChecklist
        )

    def _run(
        self,
        invocation: ToolInvocation,
        context: ToolContext,  # noqa: ARG002
    ) -> ToolResult:
        checklist = parse_tool_arguments(WorkChecklist, invocation.arguments)
        return ToolResult(
            content=checklist.model_dump_json(exclude_none=True),
            details=CustomToolCallSummary(
                tool_name=self.name,
                response_type="checklist",
                tool_result=checklist.model_dump(mode="json", exclude_none=True),
            ),
        )
