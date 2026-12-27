"""Spending limit enforcement. CE enforces the workspace pool; EE adds group
pools and per-user allowances (`ee.onyx.server.query_and_chat.token_limit`).

Two entry points share one strategy: `check_token_rate_limits` checks the
all-models limits before a request runs, and `check_model_spend_limits` checks
the limits on one model once the request has picked it."""

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from enum import Enum
from math import ceil
from threading import RLock
from typing import Protocol, TypeVar
from uuid import UUID

from cachetools import TTLCache
from fastapi import Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from onyx.auth.users import current_chat_accessible_user
from onyx.configs.constants import (
    NotificationType,
    TokenRateLimitAction,
    TokenRateLimitPeriod,
    TokenRateLimitScope,
)
from onyx.db.api_key_email import is_api_key_email_address
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import AccountType
from onyx.db.llm import fetch_model_configuration_by_id
from onyx.db.models import TokenRateLimit, User
from onyx.db.notification import batch_create_notifications
from onyx.db.token_limit import (
    UsageBaseline,
    enforced_token_rate_limit_exists,
    fetch_enforced_token_rate_limits,
    fetch_group_manager_ids,
    fetch_model_configuration_labels,
    fetch_pool_usage_baselines,
    fetch_user_email,
    fetch_user_group_enforced_token_rate_limits,
    fetch_user_group_name,
    fetch_user_usage_baselines,
    usage_baseline,
)
from onyx.db.user_usage import (
    COST_MICROS_PER_CENT,
    ModelUsageBucket,
    cost_micros,
    get_limit_usage_start,
    get_model_usage_buckets_since,
    get_period_window_reset,
    get_period_window_start,
    sum_limit_usage,
)
from onyx.db.users import get_active_admin_user_ids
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
    limit_id: int | None = None
    action: TokenRateLimitAction = TokenRateLimitAction.BLOCK
    # A percentage alert's share of its BLOCK row; None for every other row.
    threshold_percent: int | None = None
    # The source row's usage reset; see TokenRateLimit.usage_reset_at.
    usage_reset_at: datetime | None = None
    usage_baseline: float = 0.0

    def usage_start(self, now: datetime) -> datetime:
        return get_limit_usage_start(now, self.period, self.usage_reset_at)

    def used(self, usage: Sequence[ModelUsageBucket], now: datetime) -> float:
        """This period's usage of the window's models, in its unit. Cost adds
        up in whole micro-cents, so it is exact up to the budget cap."""
        tokens = self.unit == BudgetUnit.TOKENS
        scale = 1 if tokens else COST_MICROS_PER_CENT
        buckets: dict[datetime, float] = defaultdict(float)
        for bucket in usage:
            if self.model_ids and bucket.model_configuration_id not in self.model_ids:
                continue
            buckets[bucket.window_start] += (
                bucket.tokens if tokens else cost_micros(bucket.cost_cents)
            )
        return (
            sum_limit_usage(
                list(buckets.items()),
                now,
                self.period,
                self.usage_reset_at,
                round(self.usage_baseline * scale),
            )
            / scale
        )


def budget_windows(
    rate_limits: Sequence[TokenRateLimit],
    user_group_id: int | None = None,
    baselines: Mapping[int, UsageBaseline] | None = None,
) -> list[BudgetWindow]:
    """`rate_limits`: the rows of one card. A percentage ALERT_ONLY row takes
    its budgets from the card's BLOCK row for the same models and period, and
    has none without one. `baselines`: reset baselines by limit id, the user's
    own for per-user limits or the pool's sum. Without them a reset counts the
    whole reset day."""
    # An unsaved row has no action until the column default applies on insert.
    actions = {
        id(limit): limit.action or TokenRateLimitAction.BLOCK for limit in rate_limits
    }
    # A model removal that commits between loading a row and its links leaves
    # a model row with no models. It is not an all-models row.
    live = [
        limit
        for limit in rate_limits
        if not (limit.all_models is False and not limit.model_ids)
    ]
    blocks = {
        (limit.model_ids, limit.period): limit
        for limit in live
        if actions[id(limit)] == TokenRateLimitAction.BLOCK
    }
    windows: list[BudgetWindow] = []
    for limit in live:
        source: TokenRateLimit | None = limit
        percent = 100
        if limit.threshold_percent is not None:
            source = blocks.get((limit.model_ids, limit.period))
            percent = limit.threshold_percent
        if source is None:
            continue
        # A percentage alert counts the usage its BLOCK row counts, from that
        # row's reset.
        baseline = usage_baseline(source, baselines or {})
        base = BudgetWindow(
            period=limit.period,
            unit=BudgetUnit.TOKENS,
            budget=0,
            user_group_id=user_group_id,
            model_ids=limit.model_ids,
            limit_id=limit.id,
            action=actions[id(limit)],
            threshold_percent=limit.threshold_percent,
            usage_reset_at=source.usage_reset_at,
        )
        # A non-positive token budget only comes from legacy rows; never block on it.
        if source.token_budget is not None and source.token_budget > 0:
            windows.append(
                base.model_copy(
                    update={
                        "budget": source.token_budget
                        * TOKEN_BUDGET_UNIT
                        * percent
                        // 100,
                        "usage_baseline": baseline.tokens,
                    }
                )
            )
        if source.cost_budget_cents is not None:
            windows.append(
                base.model_copy(
                    update={
                        "unit": BudgetUnit.COST,
                        # In whole micro-cents, rounded up: exact for 7% of
                        # 100, and a share of a tiny budget stays above zero.
                        "budget": -(
                            -cost_micros(source.cost_budget_cents) * percent // 100
                        )
                        / COST_MICROS_PER_CENT,
                        "usage_baseline": baseline.cost_cents,
                    }
                )
            )
    return windows


_Slot = tuple[tuple[int, ...], TokenRateLimitPeriod, BudgetUnit, int | None]


def _slot(window: BudgetWindow) -> _Slot:
    """A percentage alert's threshold is part of its slot: a 50% and an 80%
    alert on one block are two alerts."""
    return (window.model_ids, window.period, window.unit, window.threshold_percent)


def _most_specific(
    defaults: Sequence[BudgetWindow], members: Sequence[BudgetWindow]
) -> dict[_Slot, BudgetWindow]:
    """Per slot (models, period, unit, threshold): the largest among the user's
    groups that set it, else the workspace default. A group that doesn't set a
    slot has no say in it."""
    chosen: dict[_Slot, BudgetWindow] = {}
    for window in members:
        current = chosen.get(_slot(window))
        if current is None or window.budget > current.budget:
            chosen[_slot(window)] = window
    for window in defaults:
        chosen.setdefault(_slot(window), window)
    return chosen


def resolve_member_allowance(
    default_limits: list[TokenRateLimit],
    member_limits_by_group: dict[int, list[TokenRateLimit]],
    user_baselines: Mapping[int, UsageBaseline] | None = None,
) -> list[BudgetWindow]:
    """The user's per-user windows. Blocks and alerts each take the most
    specific limit per slot, so an alert never replaces a block. A percentage
    alert applies only while the block it is a share of applies."""
    defaults = budget_windows(default_limits, None, user_baselines)
    members = [
        window
        for group_id, limits in member_limits_by_group.items()
        for window in budget_windows(limits, group_id, user_baselines)
    ]

    def _of(
        windows: Sequence[BudgetWindow], action: TokenRateLimitAction
    ) -> list[BudgetWindow]:
        return [window for window in windows if window.action == action]

    blocks = _most_specific(
        _of(defaults, TokenRateLimitAction.BLOCK),
        _of(members, TokenRateLimitAction.BLOCK),
    )

    def _alert_applies(window: BudgetWindow) -> bool:
        if window.threshold_percent is None:
            return True
        block = blocks.get((window.model_ids, window.period, window.unit, None))
        return block is not None and block.user_group_id == window.user_group_id

    alerts = _most_specific(
        [
            w
            for w in _of(defaults, TokenRateLimitAction.ALERT_ONLY)
            if _alert_applies(w)
        ],
        [w for w in _of(members, TokenRateLimitAction.ALERT_ONLY) if _alert_applies(w)],
    )
    return [*blocks.values(), *alerts.values()]


def blocking(
    exhausted: Sequence[tuple[BudgetWindow, datetime]],
) -> list[tuple[BudgetWindow, datetime]]:
    return [
        (window, reset)
        for window, reset in exhausted
        if window.action == TokenRateLimitAction.BLOCK
    ]


def checked_windows(
    windows: Sequence[BudgetWindow], model_configuration_id: int | None
) -> list[BudgetWindow]:
    """The check before a request picks its model (None) blocks only on
    all-models budgets, but also checks every model alert: when it blocks, the
    model check never runs, and the alert would go unsent."""
    if model_configuration_id is not None:
        return list(windows)
    return [
        window
        for window in windows
        if not window.model_ids or window.action == TokenRateLimitAction.ALERT_ONLY
    ]


def fetch_member_allowance(
    db_session: Session,
    user_id: UUID,
    model_configuration_id: int | None,
    *,
    any_model: bool = False,
) -> list[BudgetWindow]:
    """The user's per-user allowance (`resolve_member_allowance`), with the
    user's reset baselines."""
    defaults = list(
        fetch_enforced_token_rate_limits(
            db_session,
            TokenRateLimitScope.USER,
            model_configuration_id,
            any_model=any_model,
        )
    )
    members = fetch_user_group_enforced_token_rate_limits(
        db_session,
        user_id,
        TokenRateLimitScope.USER_GROUP_MEMBER,
        model_configuration_id,
        any_model=any_model,
    )
    rows = [*defaults, *(row for rows in members.values() for row in rows)]
    # Only a reset row has baselines; most checks skip the query.
    limit_ids = [limit.id for limit in rows if limit.usage_reset_at is not None]
    try:
        baselines = fetch_user_usage_baselines(db_session, user_id, limit_ids)
    except Exception:
        if not alert_only(rows):
            raise
        logger.exception("Failed to read spending limit alert baselines")
        return []
    return resolve_member_allowance(defaults, members, baselines)


class UsageScope(BaseModel):
    """What one usage query must read so every window can sum its own models."""

    cutoff: datetime
    # None: some window covers every model, so read them all.
    model_ids: tuple[int, ...] | None


def usage_scope(windows: Sequence[BudgetWindow], now: datetime) -> UsageScope | None:
    if not windows:
        return None
    cutoff = min(window.usage_start(now) for window in windows)
    if any(not window.model_ids for window in windows):
        return UsageScope(cutoff=cutoff, model_ids=None)
    model_ids = {model_id for window in windows for model_id in window.model_ids}
    return UsageScope(cutoff=cutoff, model_ids=tuple(sorted(model_ids)))


def exhausted_windows(
    windows: Sequence[BudgetWindow],
    usage: Sequence[ModelUsageBucket],
    now: datetime | None = None,
) -> list[tuple[BudgetWindow, datetime]]:
    """Each window whose current calendar period has used up its budget, with
    the time that period resets."""
    if now is None:
        now = datetime.now(timezone.utc)
    return [
        (window, get_period_window_reset(now, window.period))
        for window in windows
        if window.used(usage, now) >= window.budget
    ]


def check_budget_windows(
    db_session: Session,
    windows: Sequence[BudgetWindow],
    now: datetime,
    user_id: str | None = None,
) -> list[tuple[BudgetWindow, datetime]]:
    """The exhausted windows, from one usage query: the workspace's usage, or
    one user's."""
    scope = usage_scope(windows, now)
    if scope is None:
        return []
    usage = read_usage_for_windows(
        windows,
        lambda: get_model_usage_buckets_since(
            db_session, scope.cutoff, scope.model_ids, user_id=user_id
        ),
        {},
    ).get(None, [])
    return exhausted_windows(windows, usage, now)


_Usage = TypeVar("_Usage")


class _HasAction(Protocol):
    action: TokenRateLimitAction


def alert_only(items: Sequence[_HasAction]) -> bool:
    """An alert never fails a request: a check with no BLOCK limit or window
    to enforce logs a failed read and skips its alerts. One with a BLOCK
    re-raises, so a block is never skipped."""
    return not any(item.action == TokenRateLimitAction.BLOCK for item in items)


def read_usage_for_windows(
    windows: Sequence[BudgetWindow], read: Callable[[], _Usage], empty: _Usage
) -> _Usage:
    """A usage read for these windows: an alert-only check that fails to read
    counts no usage, so it reaches no alert."""
    try:
        return read()
    except Exception:
        if not alert_only(windows):
            raise
        logger.exception("Failed to read usage for spending limit alerts")
        return empty


def latest_reset(exhausted: Sequence[tuple[BudgetWindow, datetime]]) -> datetime | None:
    """The latest, so a client that waits it out doesn't re-trip a budget that
    clears later."""
    return max((reset for _, reset in exhausted), default=None)


"""
Workspace pool
"""


def _user_is_rate_limited_by_global(model_configuration_id: int | None) -> None:
    with get_session_with_current_tenant() as db_session:
        limits = list(
            fetch_enforced_token_rate_limits(
                db_session,
                TokenRateLimitScope.GLOBAL,
                model_configuration_id,
                any_model=model_configuration_id is None,
            )
        )
        try:
            baselines = fetch_pool_usage_baselines(db_session, limits)
        except Exception:
            if not alert_only(limits):
                raise
            logger.exception("Failed to read spending limit alert baselines")
            return
        windows = checked_windows(
            budget_windows(limits, None, baselines), model_configuration_id
        )
        now = datetime.now(timezone.utc)
        exhausted = check_budget_windows(db_session, windows, now)

    notify_reached_alerts(exhausted, now)
    exhausted = blocking(exhausted)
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
Alerts
"""

_ALERT_SUBJECTS: dict[TokenRateLimitScope, str] = {
    TokenRateLimitScope.GLOBAL: "The workspace shared budget",
    TokenRateLimitScope.USER: "A per-user limit",
    TokenRateLimitScope.USER_GROUP: "The {group} shared budget",
    TokenRateLimitScope.USER_GROUP_MEMBER: "A {group} per-member limit",
}
_PERIOD_PHRASES: dict[TokenRateLimitPeriod, str] = {
    TokenRateLimitPeriod.DAILY: "today",
    TokenRateLimitPeriod.WEEKLY: "this week",
    TokenRateLimitPeriod.MONTHLY: "this month",
}
_ADMIN_LINK = "/admin/spending-limits"


def is_shared_spend_principal(user: User) -> bool:
    """Shared principals carry traffic for many callers, so only the workspace
    pool applies to them."""
    return (
        user.is_anonymous
        or user.account_type == AccountType.SERVICE_ACCOUNT
        or is_api_key_email_address(user.email)
    )


# Cache of (tenant, limit id, models, period, period start, reset_at) this process sent. Each request
# with a reached alert would otherwise query the recipients. The short TTL lets
# an admin or manager added during the period get the alert within minutes.
# The period is in the key: a daily and a weekly period can start at the same
# time.
# (tenant, limit id, models, user for a per-user limit, period, period start, reset_at)
_AlertKey = tuple[str, int, tuple[int, ...], str, str, str, str]
_notified_alerts: TTLCache[_AlertKey, bool] = TTLCache(maxsize=10_000, ttl=5 * 60)
_notified_alerts_lock = RLock()


def _alert_description(
    db_session: Session, window: BudgetWindow, user_id: UUID | None
) -> str:
    """`user_id`: the user whose usage reached a per-user limit; None for a
    pool."""
    group_id = window.user_group_id
    group = fetch_user_group_name(db_session, group_id) if group_id else None
    if user_id is None:
        scope = (
            TokenRateLimitScope.USER_GROUP if group_id else TokenRateLimitScope.GLOBAL
        )
    else:
        scope = (
            TokenRateLimitScope.USER_GROUP_MEMBER
            if group_id
            else TokenRateLimitScope.USER
        )
    subject = _ALERT_SUBJECTS[scope].format(group=group or "group")
    labels = fetch_model_configuration_labels(db_session, set(window.model_ids))
    models = (
        ", ".join(" · ".join(labels.get(i, (str(i),))) for i in window.model_ids)
        if window.model_ids
        else "all models"
    )
    budget = (
        _format_cents(window.budget)
        if window.unit == BudgetUnit.COST
        else f"{int(window.budget):,} tokens"
    )
    description = (
        f"{subject} reached its {budget} alert on {models} "
        f"{_PERIOD_PHRASES[window.period]}. The alert itself does not block usage."
    )
    email = fetch_user_email(db_session, user_id) if user_id else None
    if email:
        description += f" Reached by {email}."
    return description


def _format_cents(cents: float) -> str:
    """Dollars to the cent, or to the micro-cent below one cent, so a
    positive amount never reads as $0.00."""
    if cents >= 1:
        return f"${cents / 100:,.2f}"
    dollars = f"{cents / 100:.8f}".rstrip("0").rstrip(".")
    return f"${dollars}"


def notify_reached_alerts(
    exhausted: Sequence[tuple[BudgetWindow, datetime]],
    now: datetime,
    user_id: UUID | None = None,
) -> None:
    """Notify admins, and a group limit's managers, of each reached ALERT_ONLY
    limit, once per recipient, limit and period, and for a per-user limit once
    per user who reaches it. `user_id` is set for per-user limits. A failure is
    logged: an alert never fails the request it was checked for."""
    tenant_id = get_current_tenant_id()
    pending: dict[_AlertKey, BudgetWindow] = {}
    for window, _ in exhausted:
        if window.action != TokenRateLimitAction.ALERT_ONLY or window.limit_id is None:
            continue
        period_start = get_period_window_start(now, window.period).isoformat()
        reset_at = (
            window.usage_reset_at.isoformat()
            if window.usage_reset_at is not None
            else ""
        )
        key = (
            tenant_id,
            window.limit_id,
            window.model_ids,
            str(user_id or ""),
            window.period.value,
            period_start,
            reset_at,
        )
        with _notified_alerts_lock:
            if key in _notified_alerts:
                continue
        pending.setdefault(key, window)
    for key, window in pending.items():
        try:
            with get_session_with_current_tenant() as db_session:
                recipients = set(get_active_admin_user_ids(db_session))
                if window.user_group_id is not None:
                    recipients |= set(
                        fetch_group_manager_ids(db_session, window.user_group_id)
                    )
                # One payload for every recipient, whatever their role, so the
                # notification's unique index dedupes concurrent sends. The
                # models are part of it: an alert edited to other models is a
                # new budget and alerts again in the same period.
                additional_data: dict[str, object] = {
                    "limit_id": window.limit_id,
                    "model_ids": list(window.model_ids),
                    "period": window.period.value,
                    "period_start": key[5],
                    **({"user_id": str(user_id)} if user_id else {}),
                    "link": (
                        _ADMIN_LINK
                        if window.user_group_id is None
                        else f"/admin/groups/{window.user_group_id}"
                    ),
                }
                if key[6]:
                    additional_data["usage_reset_at"] = key[6]
                batch_create_notifications(
                    user_ids=sorted(recipients),
                    notif_type=NotificationType.SPENDING_LIMIT_ALERT,
                    db_session=db_session,
                    title="Spending alert reached",
                    description=_alert_description(db_session, window, user_id),
                    additional_data=additional_data,
                )
        except Exception:
            logger.exception("Failed to send spending limit alert %s", key)
            continue
        with _notified_alerts_lock:
            _notified_alerts[key] = True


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
    """Whether the current tenant has a limit the check before a request picks
    its model reads: an all-models limit or a model alert. Cached per tenant so
    the common no-limits case stays cheap on every chat request."""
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
