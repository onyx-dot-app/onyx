"""EE spending limit strategy. Three checks run in parallel, and each must pass:

- workspace pool (GLOBAL): every budget must have room.
- group pools (USER_GROUP): the user passes if any of their groups with an
  applicable pool has room; pools never block across groups.
- per-user allowance: for each (period, unit), the largest USER_GROUP_MEMBER
  budget among the user's groups, else the workspace default (USER). Only the
  user's own usage counts against it.

A check on one model reads the limits that include it. Each check reads usage
once, by day and model, and each limit sums its own models."""

from datetime import datetime, timezone
from uuid import UUID

from onyx.configs.constants import TokenRateLimitAction, TokenRateLimitScope
from onyx.db.api_key import is_api_key_email_address
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import AccountType
from onyx.db.models import User
from onyx.db.token_limit import (
    fetch_pool_usage_baselines,
    fetch_user_group_enforced_token_rate_limits,
)
from onyx.db.user_usage import get_model_usage_buckets_since
from onyx.server.query_and_chat.token_limit import (
    BudgetWindow,
    _user_is_rate_limited_by_global,
    alert_only,
    blocking,
    budget_windows,
    check_budget_windows,
    checked_windows,
    exhausted_windows,
    fetch_member_allowance,
    latest_reset,
    notify_reached_alerts,
    raise_rate_limited,
    read_usage_for_windows,
    usage_scope,
)
from onyx.utils.logger import setup_logger
from onyx.utils.threadpool_concurrency import run_functions_tuples_in_parallel

logger = setup_logger()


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
        windows = checked_windows(
            fetch_member_allowance(
                db_session,
                user_id,
                model_configuration_id,
                any_model=model_configuration_id is None,
            ),
            model_configuration_id,
        )
        now = datetime.now(timezone.utc)
        exhausted = check_budget_windows(db_session, windows, now, str(user_id))

    notify_reached_alerts(exhausted, now, user_id)
    exhausted = blocking(exhausted)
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
            db_session,
            user_id,
            TokenRateLimitScope.USER_GROUP,
            model_configuration_id,
            any_model=model_configuration_id is None,
        )
        group_limits = [
            limit for limits in limits_by_group.values() for limit in limits
        ]
        try:
            baselines = fetch_pool_usage_baselines(db_session, group_limits)
        except Exception:
            if not alert_only(group_limits):
                raise
            logger.exception("Failed to read spending limit alert baselines")
            return
        windows = checked_windows(
            [
                window
                for group, limits in limits_by_group.items()
                for window in budget_windows(limits, group, baselines)
            ],
            model_configuration_id,
        )
        now = datetime.now(timezone.utc)
        scope = usage_scope(windows, now)
        usage = (
            read_usage_for_windows(
                windows,
                lambda: get_model_usage_buckets_since(
                    db_session,
                    scope.cutoff,
                    scope.model_ids,
                    user_group_ids=list(limits_by_group),
                ),
                {},
            )
            if scope
            else {}
        )
        reached: list[tuple[BudgetWindow, datetime]] = []
        resets: dict[int, datetime] = {}
        shared_model_budget = False
        for group in limits_by_group:
            group_windows = [w for w in windows if w.user_group_id == group]
            exhausted = exhausted_windows(group_windows, usage.get(group, []), now)
            reached.extend(exhausted)
            exhausted = blocking(exhausted)
            if reset := latest_reset(exhausted):
                resets[group] = reset
                shared_model_budget |= any(
                    len(window.model_ids) > 1 for window, _ in exhausted
                )

    notify_reached_alerts(reached, now)
    # A group with only alert limits has no say in blocking.
    blocking_groups = {
        window.user_group_id
        for window in windows
        if window.action == TokenRateLimitAction.BLOCK
    }
    if resets and blocking_groups <= set(resets):
        raise_rate_limited(
            TokenRateLimitScope.USER_GROUP,
            min(resets.values()),
            model_configuration_id,
            shared_model_budget=shared_model_budget,
        )
