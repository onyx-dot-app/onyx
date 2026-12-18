"""Spending limit enforcement. CE enforces the workspace pool; EE adds group
pools and per-user allowances (`ee.onyx.server.query_and_chat.token_limit`).

Two entry points share one strategy: `check_token_rate_limits` checks the
all-models limits before a request runs, and `check_model_spend_limits` checks
the limits on one model once the request has picked it."""

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from enum import Enum
from functools import partial
from math import ceil
from threading import RLock
from uuid import UUID

from cachetools import TTLCache
from fastapi import Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from onyx.auth.users import current_chat_accessible_user
from onyx.configs.constants import (
    TokenRateLimitPeriod,
    TokenRateLimitScope,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.llm import fetch_model_configuration_by_id
from onyx.db.models import TokenRateLimit, User
from onyx.db.token_limit import (
    UsageBaseline,
    enforced_token_rate_limit_exists,
    fetch_enforced_token_rate_limits,
    fetch_pool_usage_baselines,
    fetch_user_group_enforced_token_rate_limits,
    fetch_user_usage_baselines,
    usage_baseline,
)
from onyx.db.user_usage import (
    ModelFilter,
    TokenUsageBucket,
    get_limit_usage_start,
    get_period_window_reset,
    get_total_cost_cents_buckets_since,
    get_total_token_buckets_since,
    sum_limit_usage,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.utils.logger import setup_logger
from onyx.utils.variable_functionality import fetch_versioned_implementation
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

# Admin token budgets are entered in thousands of tokens; the stored value is
# multiplied by this to get the real token count enforced.
TOKEN_BUDGET_UNIT = 1000


def check_token_rate_limits(
    user: User = Depends(current_chat_accessible_user),
) -> None:
    # NOTE: the flag is cached, so the no-limits case skips the DB.
    if not any_rate_limit_exists():
        return
    _run_spend_limit_check(user, None)


def check_model_spend_limits(user: User, model_configuration_id: int | None) -> None:
    """Enforce the limits on one model. A call that ran no saved configuration
    has nothing a model limit can name."""
    if model_configuration_id is None or not any_model_spend_limit_exists():
        return
    _run_spend_limit_check(user, model_configuration_id)


def _run_spend_limit_check(user: User, model_configuration_id: int | None) -> None:
    fetch_versioned_implementation(
        "onyx.server.query_and_chat.token_limit", _check_spend_limits.__name__
    )(user, model_configuration_id)


def _check_spend_limits(_: User, model_configuration_id: int | None) -> None:
    _user_is_rate_limited_by_global(model_configuration_id)


def check_global_token_rate_limits() -> None:
    """Enforce tenant-wide budgets without requiring a user principal."""
    if any_rate_limit_exists():
        _user_is_rate_limited_by_global(None)


"""
Budget windows
"""


class BudgetUnit(str, Enum):
    TOKENS = "TOKENS"
    COST = "COST"


class BudgetWindow(BaseModel):
    """One budget of one limit row: tokens or cents for a calendar period."""

    period: TokenRateLimitPeriod
    unit: BudgetUnit
    budget: float
    user_group_id: int | None = None
    model_ids: tuple[int, ...] = ()
    # The source row's usage reset; see TokenRateLimit.usage_reset_at.
    usage_reset_at: datetime | None = None
    usage_baseline: float = 0.0

    def usage_start(self, now: datetime) -> datetime:
        return get_limit_usage_start(now, self.period, self.usage_reset_at)

    def used(self, buckets: Sequence[tuple[datetime, float]], now: datetime) -> float:
        return sum_limit_usage(
            buckets, now, self.period, self.usage_reset_at, self.usage_baseline
        )


class WindowUsage(BaseModel):
    tokens: list[tuple[datetime, float]] = []
    cost_cents: list[tuple[datetime, float]] = []


def budget_windows(
    rate_limits: Sequence[TokenRateLimit],
    user_group_id: int | None = None,
    baselines: Mapping[int, UsageBaseline] | None = None,
) -> list[BudgetWindow]:
    """`baselines`: reset baselines by limit id, the user's own for per-user
    limits or the pool's sum. Without them a reset counts the whole reset day."""
    windows: list[BudgetWindow] = []
    for limit in rate_limits:
        baseline = usage_baseline(limit, baselines or {})
        # A non-positive token budget only comes from legacy rows; never block on it.
        if limit.token_budget is not None and limit.token_budget > 0:
            windows.append(
                BudgetWindow(
                    period=limit.period,
                    unit=BudgetUnit.TOKENS,
                    budget=limit.token_budget * TOKEN_BUDGET_UNIT,
                    user_group_id=user_group_id,
                    model_ids=limit.model_ids,
                    usage_reset_at=limit.usage_reset_at,
                    usage_baseline=baseline.tokens,
                )
            )
        if limit.cost_budget_cents is not None:
            windows.append(
                BudgetWindow(
                    period=limit.period,
                    unit=BudgetUnit.COST,
                    budget=limit.cost_budget_cents,
                    user_group_id=user_group_id,
                    model_ids=limit.model_ids,
                    usage_reset_at=limit.usage_reset_at,
                    usage_baseline=baseline.cost_cents,
                )
            )
    return windows


def resolve_member_allowance(
    default_limits: list[TokenRateLimit],
    member_limits_by_group: dict[int, list[TokenRateLimit]],
    user_baselines: Mapping[int, UsageBaseline] | None = None,
) -> list[BudgetWindow]:
    """The user's budget for each (period, unit): the largest among their
    groups that set it, else the workspace default. A group that doesn't set a
    bucket has no say in it."""
    allowance: dict[
        tuple[tuple[int, ...], TokenRateLimitPeriod, BudgetUnit], BudgetWindow
    ] = {}
    for group_id, limits in member_limits_by_group.items():
        for window in budget_windows(limits, group_id, user_baselines):
            key = (window.model_ids, window.period, window.unit)
            current = allowance.get(key)
            if current is None or window.budget > current.budget:
                allowance[key] = window
    for window in budget_windows(default_limits, None, user_baselines):
        allowance.setdefault((window.model_ids, window.period, window.unit), window)
    return list(allowance.values())


def fetch_member_allowance(
    db_session: Session, user_id: UUID, model_configuration_id: int | None
) -> list[BudgetWindow]:
    """The user's per-user allowance (`resolve_member_allowance`), with the
    user's reset baselines."""
    defaults = list(
        fetch_enforced_token_rate_limits(
            db_session, TokenRateLimitScope.USER, model_configuration_id
        )
    )
    members = fetch_user_group_enforced_token_rate_limits(
        db_session,
        user_id,
        TokenRateLimitScope.USER_GROUP_MEMBER,
        model_configuration_id,
    )
    # Only a reset row has baselines; most checks skip the query.
    limit_ids = [
        limit.id
        for limit in [*defaults, *(row for rows in members.values() for row in rows)]
        if limit.usage_reset_at is not None
    ]
    return resolve_member_allowance(
        defaults,
        members,
        fetch_user_usage_baselines(db_session, user_id, limit_ids),
    )


def windows_by_model_filter(
    windows: Sequence[BudgetWindow],
) -> dict[ModelFilter, list[BudgetWindow]]:
    grouped: dict[ModelFilter, list[BudgetWindow]] = defaultdict(list)
    for window in windows:
        ids = window.model_ids
        model_filter = ids[0] if len(ids) == 1 else ids or None
        grouped[model_filter].append(window)
    return dict(grouped)


def usage_cutoff(
    now: datetime, windows: Sequence[BudgetWindow], unit: BudgetUnit
) -> datetime | None:
    """Earliest usage start among the unit's budgets, so one fetch covers
    every window; None when no budget uses the unit."""
    starts = [window.usage_start(now) for window in windows if window.unit == unit]
    return min(starts) if starts else None


def token_buckets(usage: Sequence[TokenUsageBucket]) -> list[tuple[datetime, float]]:
    return [(bucket.window_start, float(bucket.tokens)) for bucket in usage]


def exhausted_windows(
    windows: Sequence[BudgetWindow], usage: WindowUsage, now: datetime | None = None
) -> list[tuple[BudgetWindow, datetime]]:
    """Each window whose current calendar period has used up its budget, with
    the time that period resets."""
    if now is None:
        now = datetime.now(timezone.utc)
    exhausted: list[tuple[BudgetWindow, datetime]] = []
    for window in windows:
        buckets = usage.tokens if window.unit == BudgetUnit.TOKENS else usage.cost_cents
        if window.used(buckets, now) >= window.budget:
            exhausted.append((window, get_period_window_reset(now, window.period)))
    return exhausted


def check_budget_windows(
    windows: Sequence[BudgetWindow],
    now: datetime,
    fetch_tokens: Callable[[datetime, ModelFilter], list[TokenUsageBucket]],
    fetch_cost: Callable[[datetime, ModelFilter], list[tuple[datetime, float]]],
) -> list[tuple[BudgetWindow, datetime]]:
    exhausted = []
    for models, budgets in windows_by_model_filter(windows).items():
        usage = WindowUsage()
        if cutoff := usage_cutoff(now, budgets, BudgetUnit.TOKENS):
            usage.tokens = token_buckets(fetch_tokens(cutoff, models))
        if cutoff := usage_cutoff(now, budgets, BudgetUnit.COST):
            usage.cost_cents = fetch_cost(cutoff, models)
        exhausted.extend(exhausted_windows(budgets, usage, now))
    return exhausted


def latest_reset(exhausted: Sequence[tuple[BudgetWindow, datetime]]) -> datetime | None:
    """The latest, so a client that waits it out doesn't re-trip a budget that
    clears later."""
    return max((reset for _, reset in exhausted), default=None)


def _token_budget_reset(
    rate_limits: Sequence[TokenRateLimit], usage: Sequence[TokenUsageBucket]
) -> datetime | None:
    windows = [
        window
        for window in budget_windows(rate_limits)
        if window.unit == BudgetUnit.TOKENS
    ]
    return latest_reset(
        exhausted_windows(windows, WindowUsage(tokens=token_buckets(usage)))
    )


def _cost_budget_reset(
    rate_limits: Sequence[TokenRateLimit],
    cost_buckets: Sequence[tuple[datetime, float]],
) -> datetime | None:
    windows = [
        window
        for window in budget_windows(rate_limits)
        if window.unit == BudgetUnit.COST
    ]
    return latest_reset(
        exhausted_windows(windows, WindowUsage(cost_cents=list(cost_buckets)))
    )


"""
Workspace pool
"""


def _user_is_rate_limited_by_global(model_configuration_id: int | None) -> None:
    with get_session_with_current_tenant() as db_session:
        limits = list(
            fetch_enforced_token_rate_limits(
                db_session, TokenRateLimitScope.GLOBAL, model_configuration_id
            )
        )
        windows = budget_windows(
            limits, None, fetch_pool_usage_baselines(db_session, limits)
        )
        exhausted = check_budget_windows(
            windows,
            datetime.now(timezone.utc),
            partial(get_total_token_buckets_since, db_session),
            partial(get_total_cost_cents_buckets_since, db_session),
        )

    if reset := latest_reset(exhausted):
        raise_rate_limited(
            TokenRateLimitScope.GLOBAL,
            reset,
            model_configuration_id,
            shared_model_budget=any(
                len(window.model_ids) > 1 for window, _ in exhausted
            ),
        )


"""
Errors
"""

# Human-readable subject for each scope, used only in the fallback message text.
# The machine-readable scope value goes in the structured `extra` payload.
_SCOPE_LABELS: dict[TokenRateLimitScope, str] = {
    TokenRateLimitScope.GLOBAL: "your organization",
    TokenRateLimitScope.USER: "your account",
    TokenRateLimitScope.USER_GROUP: "your user group",
    TokenRateLimitScope.USER_GROUP_MEMBER: "your group allowance",
}


def _model_label(model_configuration_id: int) -> str:
    with get_session_with_current_tenant() as db_session:
        model = fetch_model_configuration_by_id(db_session, model_configuration_id)
        if model is None:
            return str(model_configuration_id)
        return model.display_name or model.name


def raise_rate_limited(
    scope: TokenRateLimitScope,
    reset_at: datetime,
    model_configuration_id: int | None = None,
    *,
    shared_model_budget: bool = False,
) -> None:
    """Raise a structured 429 with the next relevant budget reset. A limit on
    selected models names the requested model in `extra.model`."""
    retry_after_seconds = max(
        1, ceil((reset_at - datetime.now(timezone.utc)).total_seconds())
    )
    extra: dict[str, object] = {
        "scope": scope.value,
        "reset_at": reset_at.isoformat(),
        "retry_after_seconds": retry_after_seconds,
    }
    subject = _SCOPE_LABELS[scope]
    message = f"You've reached the usage budget for {subject}."
    if model_configuration_id is not None:
        model = _model_label(model_configuration_id)
        extra["model"] = model
        if shared_model_budget:
            extra["shared_model_budget"] = True
            message = f"You've reached a shared model budget for {subject}."
        else:
            message = f"You've reached the {model} budget for {subject}."
    raise OnyxError(
        OnyxErrorCode.RATE_LIMITED,
        message,
        extra=extra,
        headers={"Retry-After": str(retry_after_seconds)},
    )


"""
Fast path
"""

_ANY_RATE_LIMIT_EXISTS_CACHE_TTL_SECONDS = 60
_any_rate_limit_exists_lock = RLock()
# (tenant_id, is_model_limit) -> whether that tenant has such an enforced limit.
# Keyed by tenant so one tenant's answer never suppresses another's enforcement
# in a shared worker. The short TTL bounds staleness across processes.
_any_rate_limit_exists_cache: TTLCache[tuple[str, bool], bool] = TTLCache(
    maxsize=10_000, ttl=_ANY_RATE_LIMIT_EXISTS_CACHE_TTL_SECONDS
)


def _enforced_limit_exists(is_model_limit: bool) -> bool:
    tenant_id = get_current_tenant_id()
    key = (tenant_id, is_model_limit)
    with _any_rate_limit_exists_lock:
        cached = _any_rate_limit_exists_cache.get(key)
    if cached is not None:
        return cached

    with get_session_with_current_tenant() as db_session:
        exists = enforced_token_rate_limit_exists(db_session, is_model_limit)

    with _any_rate_limit_exists_lock:
        _any_rate_limit_exists_cache[key] = exists
    return exists


def any_rate_limit_exists() -> bool:
    """Whether the current tenant enforces any all-models limit. Cached per
    tenant so the common no-limits case stays cheap on every chat request."""
    return _enforced_limit_exists(is_model_limit=False)


def any_model_spend_limit_exists() -> bool:
    return _enforced_limit_exists(is_model_limit=True)


def invalidate_any_rate_limit_exists_cache() -> None:
    """Drop the current tenant's cached flags after a limit write so the change
    is picked up on this process without waiting for the TTL."""
    tenant_id = get_current_tenant_id()
    with _any_rate_limit_exists_lock:
        for is_model_limit in (False, True):
            _any_rate_limit_exists_cache.pop((tenant_id, is_model_limit), None)
