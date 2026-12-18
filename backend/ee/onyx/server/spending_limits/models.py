from datetime import datetime
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from onyx.configs.constants import (
    TokenRateLimitAction,
    TokenRateLimitPeriod,
    TokenRateLimitScope,
)
from onyx.server.query_and_chat.token_limit import BudgetUnit

# 1T tokens; stored in thousands so the ceiling stays inside the int32 column.
MAX_TOKEN_BUDGET_THOUSANDS = 1_000_000_000

# The smallest value the Numeric(18, 6) column stores; less rounds to zero.
MIN_COST_BUDGET_CENTS = 1e-6
# $10M; small enough that a float still resolves one micro-cent.
MAX_COST_BUDGET_CENTS = 1_000_000_000

# Keep the integer array below PostgreSQL's B-tree index entry size.
MAX_MODELS_PER_LIMIT = 500


class SpendingLimitRequest(BaseModel):
    """One limit on a card. A BLOCK row or an absolute ALERT_ONLY row sets a
    token budget (thousands), a cost budget, or both; a percentage ALERT_ONLY
    row sets only `threshold_percent`. No model ids: all models. An unknown
    field is refused: the retired `model_configuration_id` must not read as
    an all-models request."""

    model_config = ConfigDict(extra="forbid")

    period: TokenRateLimitPeriod
    model_configuration_ids: list[int] = Field(
        default_factory=list, max_length=MAX_MODELS_PER_LIMIT
    )
    token_budget: int | None = Field(default=None, ge=1, le=MAX_TOKEN_BUDGET_THOUSANDS)
    cost_budget_cents: float | None = Field(
        default=None,
        ge=MIN_COST_BUDGET_CENTS,
        le=MAX_COST_BUDGET_CENTS,
        allow_inf_nan=False,
    )
    action: TokenRateLimitAction = TokenRateLimitAction.BLOCK
    threshold_percent: int | None = Field(default=None, ge=1, le=100)

    @property
    def model_ids(self) -> tuple[int, ...]:
        return tuple(self.model_configuration_ids)

    @model_validator(mode="after")
    def validate_budgets(self) -> Self:
        ids = self.model_configuration_ids
        if len(ids) != len(set(ids)):
            raise ValueError("Select each model only once")
        ids.sort()
        has_budget = self.token_budget is not None or self.cost_budget_cents is not None
        if self.threshold_percent is not None:
            if self.action != TokenRateLimitAction.ALERT_ONLY:
                raise ValueError("Only an alert-only limit can use a percentage")
            if has_budget:
                raise ValueError("Set a percentage or budgets, not both")
        elif not has_budget:
            raise ValueError("Set a token budget, a cost budget, or both")
        return self


class SpendingLimitExpectation(BaseModel):
    """The limit's period and models as the caller last saw them. When set,
    a change or reset is refused if another change gave the limit another
    period or other models since, so it cannot act on a different budget."""

    model_config = ConfigDict(extra="forbid")

    expected_period: TokenRateLimitPeriod | None = None
    expected_model_configuration_ids: list[int] | None = None

    @model_validator(mode="after")
    def validate_expected(self) -> Self:
        if (self.expected_period is None) != (
            self.expected_model_configuration_ids is None
        ):
            raise ValueError("Set both expected fields, or neither")
        return self

    @property
    def expected(self) -> tuple[TokenRateLimitPeriod, tuple[int, ...]] | None:
        if (
            self.expected_period is None
            or self.expected_model_configuration_ids is None
        ):
            return None
        return self.expected_period, tuple(
            sorted(self.expected_model_configuration_ids)
        )


class SpendingLimitUpdate(SpendingLimitRequest, SpendingLimitExpectation):
    """A change to one limit, with the state it was based on."""


class SpendingLimitCardUpdate(BaseModel):
    """Turns every limit on one card on or off."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool


class SpendingLimitView(BaseModel):
    id: int
    period: TokenRateLimitPeriod
    model_configuration_ids: list[int] = Field(default_factory=list)
    model_names: list[str] = Field(default_factory=list)
    token_budget: int | None
    cost_budget_cents: float | None
    action: TokenRateLimitAction
    threshold_percent: int | None
    reset_at: datetime
    # Pool cards only: what the pool has used in the current period.
    used_tokens: int | None = None
    used_cost_cents: float | None = None


class SpendingLimitCard(BaseModel):
    enabled: bool
    limits: list[SpendingLimitView]


class GroupWithLimits(BaseModel):
    id: int
    name: str
    member_count: int


class GroupSpendingLimitCards(BaseModel):
    pool: SpendingLimitCard
    per_member: SpendingLimitCard


class GroupSpendingLimitsResponse(GroupSpendingLimitCards):
    """A group's own page."""

    # Models Onyx has no price for: a cost budget on them is refused.
    unpriced_model_configuration_ids: list[int] = Field(default_factory=list)


class GroupSpendingLimits(GroupSpendingLimitCards):
    user_group_id: int
    group_name: str
    member_count: int


class SpendingLimitsResponse(BaseModel):
    workspace_pool: SpendingLimitCard
    workspace_per_user: SpendingLimitCard
    groups: list[GroupSpendingLimits]
    # Models Onyx has no price for: a cost budget on them is refused.
    unpriced_model_configuration_ids: list[int] = Field(default_factory=list)


class EffectiveSpendingLimit(BaseModel):
    """One budget a user is held to, and where it comes from."""

    model_configuration_ids: list[int] = Field(default_factory=list)
    model_names: list[str] = Field(default_factory=list)
    period: TokenRateLimitPeriod
    unit: BudgetUnit
    budget: float
    scope: TokenRateLimitScope
    user_group_id: int | None
    group_name: str | None


class EffectiveSpendingLimitsResponse(BaseModel):
    user_id: str
    allowances: list[EffectiveSpendingLimit]
    # Pool budgets that also apply. Group pools never block across groups:
    # the user passes while any of their groups' pools has room.
    pools: list[EffectiveSpendingLimit]
