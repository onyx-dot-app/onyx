from uuid import UUID

from pydantic import BaseModel, Field

from onyx.agents.tools import ToolInvocation
from onyx.chat.goal_control import commit_goal_control
from onyx.chat.goal_models import (
    EvidenceText,
    GoalBudget,
    GoalReportStatus,
    GoalRunSettings,
    GoalText,
)
from onyx.db.chat_goal import create_goal, get_goal, report_goal
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.llm.models import ToolDefinition, ToolResult
from onyx.tools.interface import (
    Tool,
    parse_tool_arguments,
    tool_definition_from_arguments,
)
from onyx.tools.models import CodeModeExposure, ToolCallException, ToolContext
from onyx.tools.ordering import ToolRank


class CreateGoalArguments(BaseModel):
    objective: GoalText
    token_budget: GoalBudget | None = None


class GetGoalArguments(BaseModel):
    pass


class UpdateGoalArguments(BaseModel):
    status: GoalReportStatus
    reason: GoalText
    evidence: list[EvidenceText] = Field(default_factory=list, max_length=20)


class GoalTool(Tool):
    rank = ToolRank.GOALS
    id = None
    code_mode_exposure = CodeModeExposure.DEFERRED
    arguments: type[BaseModel]

    def __init__(
        self,
        chat_session_id: UUID,
        response_id: int,
        timezone: str,
        settings: GoalRunSettings,
    ) -> None:
        self.chat_session_id = chat_session_id
        self.response_id = response_id
        self.timezone = timezone
        self.settings = settings

    def tool_definition(self) -> ToolDefinition:
        return tool_definition_from_arguments(
            self.name, self.description, self.arguments
        )

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        args = parse_tool_arguments(self.arguments, invocation.arguments)
        try:
            with get_session_with_current_tenant() as db_session:
                if isinstance(args, CreateGoalArguments):
                    goal = create_goal(
                        db_session,
                        self.chat_session_id,
                        self.response_id,
                        args.objective,
                        args.token_budget,
                        timezone=self.timezone,
                        settings=self.settings,
                    )
                elif isinstance(args, UpdateGoalArguments):
                    goal = report_goal(
                        db_session,
                        self.chat_session_id,
                        self.response_id,
                        args.status,
                        args.reason,
                        args.evidence,
                    )
                else:
                    goal = get_goal(db_session, self.chat_session_id, self.response_id)
                if isinstance(args, UpdateGoalArguments) and args.status == "paused":
                    commit_goal_control(db_session, goal)
                else:
                    db_session.commit()
        except ValueError as exc:
            raise ToolCallException(str(exc), str(exc)) from exc
        return ToolResult(
            content=goal.model_dump_json() if goal is not None else "null"
        )


class CreateGoalTool(GoalTool):
    name = "create_goal"
    display_name = "Create goal"
    description = "Start a persistent goal only when the user explicitly asks to keep working across turns until an objective is met. Supply a token budget only when requested."
    arguments = CreateGoalArguments


class GetGoalTool(GoalTool):
    name = "get_goal"
    display_name = "Read goal"
    description = "Read the current conversation goal, its status, evidence, and remaining token allowance."
    arguments = GetGoalArguments


class UpdateGoalTool(GoalTool):
    name = "update_goal"
    display_name = "Update goal"
    description = "Complete the active goal with a reason and evidence that verifies the requested outcome. Report a blocker with its specific missing prerequisite when further work cannot advance the goal. Set paused only if the user explicitly asks to pause this goal, then stop goal work."
    arguments = UpdateGoalArguments


def make_goal_tools(
    chat_session_id: UUID, response_id: int, timezone: str, settings: GoalRunSettings
) -> list[Tool]:
    return [
        tool(chat_session_id, response_id, timezone, settings)
        for tool in (CreateGoalTool, GetGoalTool, UpdateGoalTool)
    ]
