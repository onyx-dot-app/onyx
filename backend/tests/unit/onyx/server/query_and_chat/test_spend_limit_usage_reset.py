"""A limit's usage reset counts usage exactly: buckets before the reset day's
bucket drop out, the reset day's bucket counts only what it gained after the
reset (clamped at 0), and a reset from an earlier period changes nothing. A
limit takes its baseline by id: the user's own for a per-user limit, the sum
over the covered users for a pool."""

from datetime import datetime, timedelta, timezone, tzinfo

import pytest
from sqlalchemy.orm import Session

import onyx.server.query_and_chat.token_limit as token_limit
from onyx.configs.constants import (
    TokenRateLimitAction,
    TokenRateLimitPeriod,
    TokenRateLimitScope,
)
from onyx.db.models import TokenRateLimit
from onyx.db.token_limit import UsageBaseline
from onyx.db.user_usage import (
    ModelUsageBucket,
    get_limit_usage_start,
    get_period_window_start,
    get_usage_bucket_start,
    sum_limit_usage,
)
from onyx.server.query_and_chat.token_limit import (
    budget_windows,
    exhausted_windows,
    resolve_member_allowance,
    usage_scope,
)

DAILY = TokenRateLimitPeriod.DAILY
MONTHLY = TokenRateLimitPeriod.MONTHLY
_GROUP_ID = 7
_NOW = datetime(2026, 11, 18, 15, 0, tzinfo=timezone.utc)
_RESET = datetime(2026, 11, 10, 9, 30, tzinfo=timezone.utc)
_RESET_DAY = datetime(2026, 11, 10, tzinfo=timezone.utc)


def _cost(window_start: datetime, cost_cents: float) -> list[ModelUsageBucket]:
    return [
        ModelUsageBucket(
            window_start=window_start,
            model_configuration_id=None,
            tokens=0,
            cost_cents=cost_cents,
        )
    ]


class _FixedDatetime(datetime):
    @classmethod
    def now(cls, tz: tzinfo | None = None) -> "_FixedDatetime":
        return cls.fromtimestamp(_NOW.timestamp(), tz or timezone.utc)


@pytest.fixture(autouse=True)
def _freeze_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    # exhausted_windows reads the clock; a read across UTC midnight would move
    # the daily window past the reset.
    monkeypatch.setattr(token_limit, "datetime", _FixedDatetime)


def _limit(
    period: TokenRateLimitPeriod,
    cost_budget_cents: float,
    usage_reset_at: datetime | None = None,
    scope: TokenRateLimitScope = TokenRateLimitScope.GLOBAL,
    limit_id: int | None = None,
    action: TokenRateLimitAction = TokenRateLimitAction.BLOCK,
    threshold_percent: int | None = None,
) -> TokenRateLimit:
    return TokenRateLimit(
        id=limit_id,
        enabled=True,
        cost_budget_cents=cost_budget_cents,
        period=period,
        scope=scope,
        usage_reset_at=usage_reset_at,
        action=action,
        threshold_percent=threshold_percent,
    )


def test_usage_start_is_reset_bucket_inside_period() -> None:
    assert get_limit_usage_start(_NOW, MONTHLY, _RESET) == _RESET_DAY
    assert (
        get_limit_usage_start(_NOW, MONTHLY, _RESET.replace(tzinfo=None)) == _RESET_DAY
    )


def test_usage_start_ignores_reset_before_period() -> None:
    month_start = get_period_window_start(_NOW, MONTHLY)
    assert get_limit_usage_start(_NOW, MONTHLY, _RESET - timedelta(days=20)) == (
        month_start
    )
    assert get_limit_usage_start(_NOW, MONTHLY, None) == month_start


def test_reset_day_counts_only_usage_after_reset() -> None:
    buckets = [
        (_RESET_DAY - timedelta(days=1), 50.0),
        (_RESET_DAY, 150.0),
        (_RESET_DAY + timedelta(days=1), 30.0),
    ]
    assert sum_limit_usage(buckets, _NOW, MONTHLY, _RESET, 100.0) == 80.0
    # The reset day's bucket never goes below 0.
    assert sum_limit_usage(buckets, _NOW, MONTHLY, _RESET, 400.0) == 30.0


def test_reset_from_earlier_period_ignores_baseline() -> None:
    buckets = [(get_period_window_start(_NOW, MONTHLY), 70.0)]
    old_reset = get_period_window_start(_NOW, MONTHLY) - timedelta(hours=3)
    assert sum_limit_usage(buckets, _NOW, MONTHLY, old_reset, 500.0) == 70.0


def test_pool_limit_counts_usage_after_reset() -> None:
    today = get_usage_bucket_start(_NOW)
    windows = budget_windows(
        [_limit(DAILY, 100, usage_reset_at=_NOW, limit_id=12)],
        None,
        {12: UsageBaseline(cost_cents=150)},
    )
    scope = usage_scope(windows, _NOW)
    assert scope is not None and scope.cutoff == today

    assert not exhausted_windows(windows, _cost(today, 249.0))
    assert exhausted_windows(windows, _cost(today, 250.0))


def test_per_user_limit_uses_user_baseline() -> None:
    usage = _cost(get_usage_bucket_start(_NOW), 150.0)
    limit = _limit(DAILY, 100, _NOW, TokenRateLimitScope.USER, limit_id=11)

    assert not exhausted_windows(
        budget_windows([limit], None, {11: UsageBaseline(cost_cents=150)}), usage
    )
    # Without the user's baseline the whole reset day counts.
    assert exhausted_windows(budget_windows([limit]), usage)


def test_member_allowance_keeps_chosen_row_reset() -> None:
    group_reset = _NOW - timedelta(minutes=5)
    default_reset = _NOW - timedelta(minutes=10)
    allowance = resolve_member_allowance(
        [
            _limit(DAILY, 100, scope=TokenRateLimitScope.USER, limit_id=1),
            _limit(MONTHLY, 500, default_reset, TokenRateLimitScope.USER, limit_id=2),
        ],
        {
            _GROUP_ID: [
                _limit(
                    DAILY,
                    200,
                    group_reset,
                    TokenRateLimitScope.USER_GROUP_MEMBER,
                    limit_id=3,
                )
            ]
        },
        {3: UsageBaseline(cost_cents=40), 2: UsageBaseline(cost_cents=60)},
    )
    by_period = {window.period: window for window in allowance}
    assert by_period[DAILY].user_group_id == _GROUP_ID
    assert by_period[DAILY].usage_reset_at == group_reset
    assert by_period[DAILY].usage_baseline == 40
    assert by_period[MONTHLY].user_group_id is None
    assert by_period[MONTHLY].usage_reset_at == default_reset
    assert by_period[MONTHLY].usage_baseline == 60


_MEMBER = TokenRateLimitScope.USER_GROUP_MEMBER
_ALERT = TokenRateLimitAction.ALERT_ONLY


def test_a_group_alert_does_not_replace_the_default_block() -> None:
    allowance = resolve_member_allowance(
        [_limit(DAILY, 100, scope=TokenRateLimitScope.USER, limit_id=1)],
        {_GROUP_ID: [_limit(DAILY, 50, scope=_MEMBER, limit_id=2, action=_ALERT)]},
    )
    assert sorted(window.limit_id or 0 for window in allowance) == [1, 2]


def test_a_percent_alert_goes_with_the_block_it_is_a_share_of() -> None:
    default_alert = _limit(
        DAILY, 0, scope=TokenRateLimitScope.USER, limit_id=2, action=_ALERT
    )
    default_alert.threshold_percent = 50
    default_alert.cost_budget_cents = None
    defaults = [
        _limit(DAILY, 100, scope=TokenRateLimitScope.USER, limit_id=1),
        default_alert,
    ]
    group_block = _limit(DAILY, 200, scope=_MEMBER, limit_id=3)

    # The group's block replaces the default's, so the default's 50% alert
    # (of a budget the user no longer has) goes too.
    allowance = resolve_member_allowance(defaults, {_GROUP_ID: [group_block]})
    assert [window.limit_id for window in allowance] == [3]

    group_alert = _limit(DAILY, 0, scope=_MEMBER, limit_id=4, action=_ALERT)
    group_alert.threshold_percent = 50
    group_alert.cost_budget_cents = None
    allowance = resolve_member_allowance(
        defaults, {_GROUP_ID: [group_block, group_alert]}
    )
    alert = next(window for window in allowance if window.limit_id == 4)
    assert alert.budget == 100


def _percent_alert(limit_id: int, percent: int) -> TokenRateLimit:
    alert = _limit(
        DAILY, 0, scope=TokenRateLimitScope.USER, limit_id=limit_id, action=_ALERT
    )
    alert.threshold_percent = percent
    alert.cost_budget_cents = None
    return alert


def test_a_percent_alert_is_reached_at_its_exact_share() -> None:
    block = _limit(DAILY, 100, scope=TokenRateLimitScope.USER, limit_id=1)
    windows = budget_windows([block, _percent_alert(2, 7)])
    alert = next(window for window in windows if window.limit_id == 2)
    assert alert.budget == 7
    today = get_usage_bucket_start(_NOW)
    assert exhausted_windows([alert], _cost(today, 7.0))


def test_two_percent_alerts_on_one_block_both_apply() -> None:
    allowance = resolve_member_allowance(
        [
            _limit(DAILY, 100, scope=TokenRateLimitScope.USER, limit_id=1),
            _percent_alert(2, 50),
            _percent_alert(3, 80),
        ],
        {},
    )
    assert sorted(window.limit_id or 0 for window in allowance) == [1, 2, 3]


def test_a_model_limit_left_with_no_models_is_not_an_all_models_limit() -> None:
    limit = _limit(DAILY, 100, scope=TokenRateLimitScope.USER, limit_id=1)
    limit.all_models = False
    assert budget_windows([limit]) == []


def test_a_model_limit_left_with_no_models_is_not_the_base_of_a_percent_alert() -> None:
    block = _limit(DAILY, 100, scope=TokenRateLimitScope.USER, limit_id=1)
    stale = _limit(DAILY, 1_000, scope=TokenRateLimitScope.USER, limit_id=2)
    stale.all_models = False
    windows = budget_windows([block, stale, _percent_alert(3, 50)])
    alert = next(window for window in windows if window.limit_id == 3)
    assert alert.budget == 50


def test_a_percent_of_a_tiny_budget_stays_above_zero() -> None:
    block = _limit(DAILY, 0.000001, scope=TokenRateLimitScope.USER, limit_id=1)
    windows = budget_windows([block, _percent_alert(2, 1)])
    alert = next(window for window in windows if window.limit_id == 2)
    assert alert.budget > 0
    assert not exhausted_windows([alert], [])


def test_a_failed_usage_read_skips_alerts_but_never_blocks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _fail(*_: object, **__: object) -> dict:
        raise RuntimeError("usage read failed")

    monkeypatch.setattr(token_limit, "get_model_usage_buckets_since", _fail)
    block = _limit(DAILY, 100, scope=TokenRateLimitScope.USER, limit_id=1)
    alert = _limit(DAILY, 50, scope=TokenRateLimitScope.USER, limit_id=2, action=_ALERT)
    alert_only = budget_windows([alert])
    assert token_limit.check_budget_windows(Session(), alert_only, _NOW) == []
    with pytest.raises(RuntimeError):
        token_limit.check_budget_windows(
            Session(), budget_windows([block, alert]), _NOW
        )
