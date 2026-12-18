"""EE spending limit strategy. Three checks run in parallel, and each must pass:

- workspace pool (GLOBAL): every budget must have room.
- group pools (USER_GROUP): the user passes if any of their groups with an
  applicable pool has room; pools never block across groups.
- per-user allowance: for each (period, unit), the largest USER_GROUP_MEMBER
  budget among the user's groups, else the workspace default (USER). Only the
  user's own usage counts against it.

A check on one model reads the limits that include it and counts usage of each limit’s model selection."""

from collections import defaultdict
from datetime import datetime, timezone
from functools import partial
from uuid import UUID

from onyx.configs.constants import TokenRateLimitScope
from onyx.db.api_key import is_api_key_email_address
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import AccountType
from onyx.db.models import User
from onyx.db.token_limit import (
    fetch_pool_usage_baselines,
    fetch_user_group_enforced_token_rate_limits,
)
from onyx.db.user_usage import (
    get_group_cost_cents_buckets_since,
    get_group_token_buckets_since,
    get_user_cost_cents_buckets_since,
    get_user_token_buckets_since,
)
from onyx.server.query_and_chat.token_limit import (
    BudgetUnit,
    BudgetWindow,
    WindowUsage,
    _user_is_rate_limited_by_global,
    budget_windows,
    check_budget_windows,
    exhausted_windows,
    fetch_member_allowance,
    latest_reset,
    raise_rate_limited,
    token_buckets,
    usage_cutoff,
    windows_by_model_filter,
)
from onyx.utils.threadpool_concurrency import run_functions_tuples_in_parallel


def is_shared_spend_principal(user: User) -> bool:
    """Shared principals carry traffic for many callers, so only the workspace
    pool applies to them."""
    return (
        user.is_anonymous
        or user.account_type == AccountType.SERVICE_ACCOUNT
        or is_api_key_email_address(user.email)
    )


def _check_spend_limits(user: User, model_configuration_id: int | None) -> None:
    if is_shared_spend_principal(user):
        _user_is_rate_limited_by_global(model_configuration_id)
        return

    run_functions_tuples_in_parallel(
        [
            (_user_is_rate_limited, (user.id, model_configuration_id)),
            (_user_is_rate_limited_by_group, (user.id, model_configuration_id)),
            (_user_is_rate_limited_by_global, (model_configuration_id,)),
        ]
    )


"""
Per-user allowance
"""


def _user_is_rate_limited(user_id: UUID, model_configuration_id: int | None) -> None:
    with get_session_with_current_tenant() as db_session:
        windows = fetch_member_allowance(db_session, user_id, model_configuration_id)
        exhausted = check_budget_windows(
            windows,
            datetime.now(timezone.utc),
            partial(get_user_token_buckets_since, db_session, str(user_id)),
            partial(get_user_cost_cents_buckets_since, db_session, str(user_id)),
        )

    if reset := latest_reset(exhausted):
        from_group = any(window.user_group_id is not None for window, _ in exhausted)
        raise_rate_limited(
            (
                TokenRateLimitScope.USER_GROUP_MEMBER
                if from_group
                else TokenRateLimitScope.USER
            ),
            reset,
            model_configuration_id,
            shared_model_budget=any(
                len(window.model_ids) > 1 for window, _ in exhausted
            ),
        )


"""
Group pools
"""


def _user_is_rate_limited_by_group(
    user_id: UUID, model_configuration_id: int | None
) -> None:
    with get_session_with_current_tenant() as db_session:
        limits_by_group = fetch_user_group_enforced_token_rate_limits(
            db_session, user_id, TokenRateLimitScope.USER_GROUP, model_configuration_id
        )
        baselines = fetch_pool_usage_baselines(
            db_session,
            [limit for limits in limits_by_group.values() for limit in limits],
        )
        windows = [
            window
            for group, limits in limits_by_group.items()
            for window in budget_windows(limits, group, baselines)
        ]
        now = datetime.now(timezone.utc)
        resets: dict[int, datetime] = {}
        shared_model_budget = False
        for models, budgets in windows_by_model_filter(windows).items():
            groups: dict[int, list[BudgetWindow]] = defaultdict(list)
            for window in budgets:
                if window.user_group_id is not None:
                    groups[window.user_group_id].append(window)
            usage = {group: WindowUsage() for group in groups}
            if cutoff := usage_cutoff(now, budgets, BudgetUnit.TOKENS):
                for group, tokens in get_group_token_buckets_since(
                    db_session, list(groups), cutoff, models
                ).items():
                    usage[group].tokens = token_buckets(tokens)
            if cutoff := usage_cutoff(now, budgets, BudgetUnit.COST):
                for group, cost in get_group_cost_cents_buckets_since(
                    db_session, list(groups), cutoff, models
                ).items():
                    usage[group].cost_cents = cost
            for group, group_budgets in groups.items():
                if reset := latest_reset(
                    exhausted_windows(group_budgets, usage[group], now)
                ):
                    resets[group] = max(resets.get(group, reset), reset)
                    shared_model_budget |= isinstance(models, tuple)

    if resets and all(window.user_group_id in resets for window in windows):
        raise_rate_limited(
            TokenRateLimitScope.USER_GROUP,
            min(resets.values()),
            model_configuration_id,
            shared_model_budget=shared_model_budget,
        )
