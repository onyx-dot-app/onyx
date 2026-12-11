from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    computed_field,
)

from onyx.llm.override_models import LLMOverride
from onyx.tools.models import ToolOptions, WorkChecklist
from onyx.utils.postgres_sanitization import sanitize_json_like


class GoalRunSettings(BaseModel):
    model: LLMOverride
    tool_options: ToolOptions


DEFAULT_GOAL_TOKEN_BUDGET = 100_000
MAX_GOAL_TOKEN_BUDGET = 1_000_000
GoalBudget = Annotated[int, Field(gt=0, le=MAX_GOAL_TOKEN_BUDGET, strict=True)]
GoalText = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=4000),
    BeforeValidator(sanitize_json_like),
]
EvidenceText = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=1000),
    BeforeValidator(sanitize_json_like),
]
GoalStatus = Literal[
    "active", "paused", "blocked", "budget_limited", "complete", "cleared"
]
GoalAction = Literal["pause", "resume", "clear"]
GoalReportStatus = Literal["complete", "blocked", "paused"]


class GoalView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    chat_session_id: UUID
    origin_message_id: int
    tip_message_id: int
    objective: str
    status: GoalStatus
    revision: int
    token_budget: int
    tokens_used: int
    reason: str | None
    evidence: list[str]
    checklist: WorkChecklist | None = None

    @computed_field
    @property
    def remaining_tokens(self) -> int:
        return max(0, self.token_budget - self.tokens_used)
