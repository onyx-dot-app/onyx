from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    computed_field,
    field_validator,
    model_validator,
)

from onyx.llm.override_models import LLMOverride
from onyx.tools.models import ToolOptions


class GoalRunSettings(BaseModel):
    model: LLMOverride
    tool_options: ToolOptions


DEFAULT_GOAL_TOKEN_BUDGET = 100_000
MAX_GOAL_TOKEN_BUDGET = 1_000_000
GoalBudget = Annotated[int, Field(gt=0, le=MAX_GOAL_TOKEN_BUDGET, strict=True)]
GoalText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)
]
EvidenceText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)
]
GoalStatus = Literal[
    "active", "paused", "blocked", "budget_limited", "complete", "cleared"
]
GoalAction = Literal["pause", "resume", "clear"]
GoalReportStatus = Literal["complete", "blocked", "paused"]


class ChecklistItem(BaseModel):
    step: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)
    ]
    status: Literal["pending", "in_progress", "completed"]


class WorkChecklist(BaseModel):
    plan: list[ChecklistItem] = Field(max_length=20)
    explanation: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def validate_active_step(self) -> Self:
        if sum(item.status == "in_progress" for item in self.plan) > 1:
            raise ValueError("At most one checklist step can be in progress")
        return self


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

    @field_validator("checklist", mode="before")
    @classmethod
    def read_saved_checklist(cls, value: object) -> object:
        if isinstance(value, str):
            return WorkChecklist.model_validate_json(value)
        return value

    @computed_field
    @property
    def remaining_tokens(self) -> int:
        return max(0, self.token_budget - self.tokens_used)
