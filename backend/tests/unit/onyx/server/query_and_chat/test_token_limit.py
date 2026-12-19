"""Unit tests for token-rate-limit enforcement (in-memory SQLite).

Guards the admin-facing unit: a stored ``token_budget`` of N is in thousands,
so it enforces at N * 1000 tokens (the Onyx convention).
"""

import datetime
from collections.abc import Generator
from typing import cast

import pytest
from sqlalchemy import Table, create_engine
from sqlalchemy.dialects.postgresql import JSONB as PGJSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.engine import Engine
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, sessionmaker

import onyx.server.query_and_chat.token_limit as token_limit
from onyx.configs.constants import TokenRateLimitAction, TokenRateLimitPeriod
from onyx.db.llm_usage import LLMUsageRecord
from onyx.db.models import TokenRateLimit, TokenRateLimitScope, UserUsage
from onyx.db.token_limit import UsageBaseline
from onyx.db.user_usage import (
    ModelUsageBucket,
    get_period_window_reset,
    get_period_window_start,
    record_user_usage,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.query_and_chat.token_limit import (
    BudgetUnit,
    BudgetWindow,
    budget_windows,
    exhausted_windows,
    latest_reset,
)


def _budget_reset(
    rate_limits: list[TokenRateLimit], usage: list[ModelUsageBucket]
) -> datetime.datetime | None:
    return latest_reset(exhausted_windows(budget_windows(rate_limits), usage))


def _is_rate_limited(
    rate_limits: list[TokenRateLimit], usage: list[ModelUsageBucket]
) -> bool:
    return _budget_reset(rate_limits, usage) is not None


def _bucket(
    window_start: datetime.datetime, tokens: int = 0, cost_cents: float = 0.0
) -> ModelUsageBucket:
    return ModelUsageBucket(
        window_start=window_start,
        model_configuration_id=None,
        tokens=tokens,
        cost_cents=cost_cents,
    )


# Postgres-only column types -> SQLite equivalents so the real UserUsage table
# can back the real cost-source query path.
@compiles(PGUUID, "sqlite")
def _compile_pguuid_sqlite(_e: object, _c: object, **_kw: object) -> str:
    return "CHAR(36)"


@compiles(PGJSONB, "sqlite")
def _compile_jsonb_sqlite(_e: object, _c: object, **_kw: object) -> str:
    return "JSON"


@pytest.fixture
def db_session() -> Generator[Session, None, None]:
    engine: Engine = create_engine("sqlite://")
    # Only the table under test; user-group FK is not exercised here.
    cast(Table, TokenRateLimit.__table__).create(bind=engine)
    SessionLocal = sessionmaker(bind=engine)
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


def _make_limit(token_budget: int) -> TokenRateLimit:
    return TokenRateLimit(
        enabled=True,
        token_budget=token_budget,
        period=TokenRateLimitPeriod.DAILY,
        scope=TokenRateLimitScope.GLOBAL,
    )


def _usage(token_count: int) -> list[ModelUsageBucket]:
    return [_bucket(datetime.datetime.now(tz=datetime.timezone.utc), token_count)]


class TestIsRateLimitedUnit:
    def test_budget_is_in_thousands(self) -> None:
        limit = _make_limit(token_budget=12)
        assert _is_rate_limited([limit], _usage(11_999)) is False
        assert _is_rate_limited([limit], _usage(12_000)) is True
        assert _is_rate_limited([limit], _usage(12_001)) is True

    def test_below_budget_not_limited(self) -> None:
        limit = _make_limit(token_budget=1000)  # 1,000,000 tokens
        assert _is_rate_limited([limit], _usage(999_999)) is False

    def test_at_budget_is_limited(self) -> None:
        limit = _make_limit(token_budget=1000)  # 1,000,000 tokens
        assert _is_rate_limited([limit], _usage(1_000_000)) is True

    def test_cost_only_limit_is_token_exempt(self) -> None:
        # A cost-only limit (token_budget=None) must NOT block on tokens — a 0
        # would make tokens_used >= 0 always true and block every request.
        cost_only = TokenRateLimit(
            enabled=True,
            token_budget=None,
            cost_budget_cents=500.0,
            period=TokenRateLimitPeriod.DAILY,
            scope=TokenRateLimitScope.GLOBAL,
        )
        assert _is_rate_limited([cost_only], _usage(10_000_000)) is False

    def test_zero_token_budget_does_not_block(self) -> None:
        # A legacy/edge token_budget of 0 must be treated as no token limit, not
        # "block at 0 tokens" (which would reject every request).
        zero = TokenRateLimit(
            enabled=True,
            token_budget=0,
            cost_budget_cents=500.0,
            period=TokenRateLimitPeriod.DAILY,
            scope=TokenRateLimitScope.GLOBAL,
        )
        assert _is_rate_limited([zero], _usage(10_000_000)) is False

    def test_latest_reset_among_exceeded_wins(self) -> None:
        # The max across exceeded limits, so a retry can't re-trip a limit that
        # clears later. Order must not matter.
        now = datetime.datetime.now(datetime.timezone.utc)
        daily = _make_limit(token_budget=1)
        weekly = _make_limit(token_budget=1)
        weekly.period = TokenRateLimitPeriod.WEEKLY
        for order in ([daily, weekly], [weekly, daily]):
            assert _budget_reset(order, _usage(10_000)) == get_period_window_reset(
                now, TokenRateLimitPeriod.WEEKLY
            )

    def test_monthly_window_counts_only_this_calendar_month(self) -> None:
        limit = _make_limit(token_budget=1)
        limit.period = TokenRateLimitPeriod.MONTHLY
        month_start = get_period_window_start(
            datetime.datetime.now(datetime.timezone.utc), TokenRateLimitPeriod.MONTHLY
        )

        assert _is_rate_limited([limit], [_bucket(month_start, 1_000)])
        assert not _is_rate_limited(
            [limit], [_bucket(month_start - datetime.timedelta(days=1), 1_000)]
        )


def _structured_reset_at(
    exc: OnyxError, scope: TokenRateLimitScope
) -> datetime.datetime:
    assert exc.error_code is OnyxErrorCode.RATE_LIMITED
    assert exc.status_code == 429
    assert "usage budget" in exc.detail

    extra = exc.extra or {}
    assert extra["scope"] == scope.value
    reset_at = datetime.datetime.fromisoformat(cast(str, extra["reset_at"]))
    retry_after_seconds = cast(int, extra["retry_after_seconds"])
    assert exc.headers == {"Retry-After": str(retry_after_seconds)}
    return reset_at


def _assert_reset(
    exc: OnyxError,
    scope: TokenRateLimitScope,
    period: TokenRateLimitPeriod = TokenRateLimitPeriod.DAILY,
) -> None:
    reset_at = _structured_reset_at(exc, scope)
    assert reset_at == get_period_window_reset(
        datetime.datetime.now(tz=datetime.timezone.utc), period
    )


class TestRaiseRateLimited:
    def test_global_scope_shape(self) -> None:
        reset_at = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(
            hours=2
        )
        with pytest.raises(OnyxError) as ei:
            token_limit.raise_rate_limited(TokenRateLimitScope.GLOBAL, reset_at)
        assert _structured_reset_at(ei.value, TokenRateLimitScope.GLOBAL) == reset_at


def _patch_usage(
    monkeypatch: pytest.MonkeyPatch, usage: list[ModelUsageBucket]
) -> None:
    monkeypatch.setattr(
        token_limit, "get_model_usage_buckets_since", lambda *_, **__: {None: usage}
    )


class _SessionCtx:
    """Minimal stand-in for get_session_with_current_tenant (only the limit fetch is patched)."""

    def __enter__(self) -> object:
        return object()

    def __exit__(self, *args: object) -> None:
        return None


class TestGlobalRejectionPath:
    """CE path: a global limit over budget raises the structured 429."""

    def test_over_global_budget_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        limit = _make_limit(token_budget=1000)
        limit.period = TokenRateLimitPeriod.WEEKLY

        monkeypatch.setattr(
            token_limit, "get_session_with_current_tenant", lambda: _SessionCtx()
        )
        monkeypatch.setattr(
            token_limit,
            "fetch_enforced_token_rate_limits",
            lambda *_, **__: [limit],
        )
        _patch_usage(monkeypatch, _usage(1_500_000))

        with pytest.raises(OnyxError) as ei:
            token_limit._user_is_rate_limited_by_global(None)
        _assert_reset(ei.value, TokenRateLimitScope.GLOBAL, TokenRateLimitPeriod.WEEKLY)

    def test_under_global_budget_does_not_raise(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        limit = _make_limit(token_budget=1000)
        monkeypatch.setattr(
            token_limit, "get_session_with_current_tenant", lambda: _SessionCtx()
        )
        monkeypatch.setattr(
            token_limit,
            "fetch_enforced_token_rate_limits",
            lambda *_, **__: [limit],
        )
        _patch_usage(monkeypatch, _usage(10))

        token_limit._user_is_rate_limited_by_global(None)  # no raise


def _cost_limit(
    cost_budget_cents: float | None,
    scope: TokenRateLimitScope,
    period: TokenRateLimitPeriod = TokenRateLimitPeriod.DAILY,
    token_budget: int | None = 10**12,
) -> TokenRateLimit:
    limit = TokenRateLimit(
        enabled=True,
        token_budget=token_budget,
        period=period,
        scope=scope,
    )
    limit.cost_budget_cents = cost_budget_cents
    return limit


def _recent_cost_buckets(total: float) -> list[ModelUsageBucket]:
    """A single just-now cost bucket, so it lands inside any limit's window."""
    return [_bucket(datetime.datetime.now(datetime.timezone.utc), cost_cents=total)]


class TestCostBudgetReset:
    """Unit of the shared cost evaluator (no DB; cost buckets are injected)."""

    def test_current_day_usage_expires_at_calendar_reset(self) -> None:
        now = datetime.datetime.now(datetime.timezone.utc)
        limit = _cost_limit(
            100.0, TokenRateLimitScope.USER, TokenRateLimitPeriod.WEEKLY
        )
        assert _budget_reset(
            [limit], _recent_cost_buckets(150.0)
        ) == get_period_window_reset(now, TokenRateLimitPeriod.WEEKLY)

    def test_oldest_weekly_usage_expires_at_calendar_reset(self) -> None:
        now = datetime.datetime.now(datetime.timezone.utc)
        limit = _cost_limit(
            100.0, TokenRateLimitScope.USER, TokenRateLimitPeriod.WEEKLY
        )
        oldest_day = [
            _bucket(
                get_period_window_start(now, TokenRateLimitPeriod.WEEKLY),
                cost_cents=150.0,
            )
        ]
        assert _budget_reset([limit], oldest_day) == get_period_window_reset(
            now, TokenRateLimitPeriod.WEEKLY
        )

    def test_over_cost_budget_returns_reset(self) -> None:
        limit = _cost_limit(100.0, TokenRateLimitScope.USER)
        assert _budget_reset([limit], _recent_cost_buckets(150.0)) is not None

    def test_under_cost_budget_returns_none(self) -> None:
        limit = _cost_limit(100.0, TokenRateLimitScope.USER)
        assert _budget_reset([limit], _recent_cost_buckets(99.99)) is None

    def test_at_cost_budget_triggers(self) -> None:
        limit = _cost_limit(100.0, TokenRateLimitScope.USER)
        assert _budget_reset([limit], _recent_cost_buckets(100.0)) is not None

    def test_model_subtotals_that_reach_the_budget_exactly_trigger(self) -> None:
        # As floats, 0.7 + 0.1 + 0.1 + 0.1 is 0.9999999999999999.
        limit = _cost_limit(1.0, TokenRateLimitScope.USER)
        now = datetime.datetime.now(datetime.timezone.utc)
        usage = [
            ModelUsageBucket(
                window_start=now,
                model_configuration_id=model_id,
                tokens=0,
                cost_cents=cost,
            )
            for model_id, cost in enumerate((0.7, 0.1, 0.1, 0.1))
        ]
        assert _budget_reset([limit], usage) is not None

    def test_a_percent_alert_counts_from_its_block_rows_reset(self) -> None:
        now = datetime.datetime.now(datetime.timezone.utc)
        block = _cost_limit(100.0, TokenRateLimitScope.USER, token_budget=None)
        block.id = 1
        block.action = TokenRateLimitAction.BLOCK
        block.usage_reset_at = now
        alert = _cost_limit(None, TokenRateLimitScope.USER, token_budget=None)
        alert.id = 2
        alert.action = TokenRateLimitAction.ALERT_ONLY
        alert.threshold_percent = 50
        baselines = {1: UsageBaseline(cost_cents=80.0)}
        windows = budget_windows([block, alert], None, baselines)
        alert_window = next(w for w in windows if w.limit_id == 2)
        assert alert_window.usage_reset_at == now
        assert alert_window.usage_baseline == 80.0
        # 90 before the reset's baseline of 80 is 10 since it: under half.
        reset_day = get_period_window_start(now, TokenRateLimitPeriod.DAILY)
        usage = [_bucket(reset_day, cost_cents=90.0)]
        assert not exhausted_windows([alert_window], usage, now)

    def test_row_without_cost_budget_is_exempt(self) -> None:
        # token-only row (cost_budget_cents is None) is never cost-limited
        limit = _cost_limit(None, TokenRateLimitScope.USER)
        assert _budget_reset([limit], _recent_cost_buckets(10**9)) is None


class TestGlobalCostRejectionPath:
    """CE global path: a global cost budget summed across the tenant raises."""

    def test_over_global_cost_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        limit = _cost_limit(500.0, TokenRateLimitScope.GLOBAL)
        monkeypatch.setattr(
            token_limit, "get_session_with_current_tenant", lambda: _SessionCtx()
        )
        monkeypatch.setattr(
            token_limit, "fetch_enforced_token_rate_limits", lambda *_, **__: [limit]
        )
        # under token budget so only cost can trigger
        _patch_usage(monkeypatch, _recent_cost_buckets(600.0))

        with pytest.raises(OnyxError) as ei:
            token_limit._user_is_rate_limited_by_global(None)
        _assert_reset(ei.value, TokenRateLimitScope.GLOBAL)

    def test_under_global_cost_does_not_raise(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        limit = _cost_limit(500.0, TokenRateLimitScope.GLOBAL)
        monkeypatch.setattr(
            token_limit, "get_session_with_current_tenant", lambda: _SessionCtx()
        )
        monkeypatch.setattr(
            token_limit, "fetch_enforced_token_rate_limits", lambda *_, **__: [limit]
        )
        _patch_usage(monkeypatch, _recent_cost_buckets(100.0))

        token_limit._user_is_rate_limited_by_global(None)  # no raise

    def test_one_query_covers_every_budget(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Token and cost budgets with different periods read usage in one
        query, from the earliest period start."""
        now = datetime.datetime.now(datetime.timezone.utc)
        month_start = get_period_window_start(now, TokenRateLimitPeriod.MONTHLY)
        token_limit_row = _make_limit(token_budget=1)
        token_limit_row.period = TokenRateLimitPeriod.MONTHLY
        cost_limit_row = _cost_limit(
            500.0, TokenRateLimitScope.GLOBAL, token_budget=None
        )
        calls: list[tuple[datetime.datetime, object]] = []

        monkeypatch.setattr(
            token_limit, "get_session_with_current_tenant", lambda: _SessionCtx()
        )
        monkeypatch.setattr(
            token_limit,
            "fetch_enforced_token_rate_limits",
            lambda *_, **__: [token_limit_row, cost_limit_row],
        )

        def _fetch(
            _session: object,
            cutoff: datetime.datetime,
            model_ids: object,
            **_: object,
        ) -> dict[int | None, list[ModelUsageBucket]]:
            calls.append((cutoff, model_ids))
            return {None: [_bucket(month_start, tokens=1_000, cost_cents=1.0)]}

        monkeypatch.setattr(token_limit, "get_model_usage_buckets_since", _fetch)

        with pytest.raises(OnyxError) as exc_info:
            token_limit._user_is_rate_limited_by_global(None)

        _assert_reset(
            exc_info.value, TokenRateLimitScope.GLOBAL, TokenRateLimitPeriod.MONTHLY
        )
        assert calls == [(month_start, None)]

    def test_each_limit_counts_only_its_models(self) -> None:
        now = datetime.datetime.now(datetime.timezone.utc)
        windows = [
            BudgetWindow(
                period=TokenRateLimitPeriod.DAILY,
                unit=BudgetUnit.COST,
                budget=100.0,
                model_ids=model_ids,
            )
            for model_ids in ((1, 2), (3,), ())
        ]
        usage = [
            ModelUsageBucket(
                window_start=now,
                model_configuration_id=model_id,
                tokens=0,
                cost_cents=60,
            )
            for model_id in (1, 2, 3)
        ]

        exhausted = exhausted_windows(windows, usage, now)
        assert [window.model_ids for window, _ in exhausted] == [(1, 2), ()]


class _RealLedgerSessionCtx:
    """Yields a real SQLite session backing the actual UserUsage cost query."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def __enter__(self) -> Session:
        return self._session

    def __exit__(self, *args: object) -> None:
        return None


@pytest.fixture
def ledger_session() -> Generator[Session, None, None]:
    engine: Engine = create_engine("sqlite://")
    cast(Table, UserUsage.__table__).create(bind=engine)
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()


class TestCostEnforcementRealLedgerPath:
    """The global cost gate reads UTC-day buckets from the real ledger query."""

    def test_current_day_blocks_against_real_ledger(
        self, monkeypatch: pytest.MonkeyPatch, ledger_session: Session
    ) -> None:
        import uuid

        now = datetime.datetime.now(tz=datetime.timezone.utc)
        ledger_window = get_period_window_start(now, TokenRateLimitPeriod.DAILY)
        record_user_usage(
            ledger_session,
            str(uuid.uuid4()),
            LLMUsageRecord(
                model="m",
                flow="CHAT",
                provider=None,
                model_configuration_id=None,
                input_tokens=1,
                output_tokens=1,
                cache_read_tokens=0,
                cost_cents=500.0,
                window_start=ledger_window,
            ),
        )

        limit = _cost_limit(100.0, TokenRateLimitScope.GLOBAL)
        monkeypatch.setattr(
            token_limit,
            "get_session_with_current_tenant",
            lambda: _RealLedgerSessionCtx(ledger_session),
        )
        monkeypatch.setattr(
            token_limit, "fetch_enforced_token_rate_limits", lambda *_, **__: [limit]
        )

        with pytest.raises(OnyxError) as ei:
            token_limit._user_is_rate_limited_by_global(None)
        _assert_reset(ei.value, TokenRateLimitScope.GLOBAL)

    def test_window_rollover_does_not_count(
        self, monkeypatch: pytest.MonkeyPatch, ledger_session: Session
    ) -> None:
        import uuid

        now = datetime.datetime.now(tz=datetime.timezone.utc)
        current = get_period_window_start(now, TokenRateLimitPeriod.DAILY)
        prior = current - datetime.timedelta(days=1)
        record_user_usage(
            ledger_session,
            str(uuid.uuid4()),
            LLMUsageRecord(
                model="m",
                flow="CHAT",
                provider=None,
                model_configuration_id=None,
                input_tokens=1,
                output_tokens=1,
                cache_read_tokens=0,
                cost_cents=9999.0,
                window_start=prior,
            ),
        )

        limit = _cost_limit(100.0, TokenRateLimitScope.GLOBAL)
        monkeypatch.setattr(
            token_limit,
            "get_session_with_current_tenant",
            lambda: _RealLedgerSessionCtx(ledger_session),
        )
        monkeypatch.setattr(
            token_limit, "fetch_enforced_token_rate_limits", lambda *_, **__: [limit]
        )

        token_limit._user_is_rate_limited_by_global(None)  # no raise


class TestAlertOnlyReadFailures:
    """An alert never fails a request: a failed baseline read skips an
    alert-only check, and still fails one with a BLOCK limit."""

    def _setup(
        self, monkeypatch: pytest.MonkeyPatch, action: TokenRateLimitAction
    ) -> None:
        limit = _cost_limit(500.0, TokenRateLimitScope.GLOBAL)
        limit.action = action

        def _fail(*_: object, **__: object) -> dict:
            raise RuntimeError("baseline read failed")

        monkeypatch.setattr(
            token_limit, "get_session_with_current_tenant", lambda: _SessionCtx()
        )
        monkeypatch.setattr(
            token_limit, "fetch_enforced_token_rate_limits", lambda *_, **__: [limit]
        )
        monkeypatch.setattr(token_limit, "fetch_pool_usage_baselines", _fail)

    def test_an_alert_only_check_skips_a_failed_baseline_read(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._setup(monkeypatch, TokenRateLimitAction.ALERT_ONLY)
        token_limit._user_is_rate_limited_by_global(None)

    def test_a_check_with_a_block_raises_a_failed_baseline_read(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._setup(monkeypatch, TokenRateLimitAction.BLOCK)
        with pytest.raises(RuntimeError):
            token_limit._user_is_rate_limited_by_global(None)


def test_a_sub_cent_alert_amount_never_reads_as_zero() -> None:
    assert token_limit._format_cents(0.000001) == "$0.00000001"
    assert token_limit._format_cents(0.5) == "$0.005"
    assert token_limit._format_cents(150_000) == "$1,500.00"
