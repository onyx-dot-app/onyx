"""Unit tests for the usage limit policies, their windows and enforcement."""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from functools import partial
from unittest.mock import ANY, MagicMock, patch
from uuid import UUID

import pytest

from onyx.configs.constants import DocumentSource, MilestoneRecordType
from onyx.db.enums import ProcessingMode
from onyx.db.usage import UsageLimitExceededError, UsagePeriod, UsageType
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server import usage_limits
from onyx.server.models import (
    Allowance,
    LimitMeasure,
    LimitPolicy,
    LimitPolicyName,
    LimitScope,
    LimitWindow,
    WindowAnchor,
)
from onyx.server.tenant_usage_limits import TenantUsageLimitOverrides
from onyx.server.usage_limits import (
    CALENDAR_WEEK,
    CLOUD_PAID,
    CLOUD_TRIAL,
    NO_LIMIT,
    PLAYGROUND,
    TENANT_WEEK,
    WHOLE_TRIAL,
    check_llm_cost_limit_for_provider,
    check_usage_and_raise,
    get_limit_for_usage_type,
    period_for,
    policy_for_plan,
    record_usage,
)

_TENANT = "tenant_test"


# Cloud limits these. Image generations are limited on the playground only.
_CLOUD_TYPES = {
    UsageType.LLM_COST,
    UsageType.CHUNKS_INDEXED,
    UsageType.API_CALLS,
    UsageType.NON_STREAMING_API_CALLS,
}


class TestPolicies:
    @pytest.mark.parametrize(
        "policy", [CLOUD_TRIAL, CLOUD_PAID], ids=lambda p: p.name.value
    )
    def test_cloud_policies_cover_their_types_as_weekly_tenant_counters(
        self, policy: LimitPolicy
    ) -> None:
        assert set(policy.allowances) == _CLOUD_TYPES
        for usage_type in _CLOUD_TYPES:
            allowance = policy.allowances[usage_type]
            assert allowance.scope == LimitScope.TENANT
            assert allowance.measure == LimitMeasure.COUNTER
            assert allowance.window == CALENDAR_WEEK
            assert allowance.override_field is not None

    def test_override_fields_name_the_plan(self) -> None:
        for usage_type in _CLOUD_TYPES:
            trial = CLOUD_TRIAL.allowances[usage_type].override_field
            paid = CLOUD_PAID.allowances[usage_type].override_field
            assert trial is not None and trial.value.endswith("_trial")
            assert paid is not None and paid.value.endswith("_paid")

    def test_every_policy_name_has_one_policy(self) -> None:
        assert {CLOUD_TRIAL.name, CLOUD_PAID.name, PLAYGROUND.name} == set(
            LimitPolicyName
        )

    def test_plan_selects_policy(self) -> None:
        assert policy_for_plan(True) is CLOUD_TRIAL
        assert policy_for_plan(False) is CLOUD_PAID

    def test_calendar_window_without_length_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="needs a length"):
            LimitWindow(anchor=WindowAnchor.CALENDAR)

    def test_non_positive_window_length_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="must be positive"):
            LimitWindow(anchor=WindowAnchor.TENANT_START, length_seconds=0)

    def test_counter_without_window_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="needs a window"):
            Allowance(limit=100)


class TestGetLimitForUsageType:
    def test_policy_amount_when_no_override(self) -> None:
        with patch.object(usage_limits, "_get_tenant_override", return_value=None):
            assert (
                get_limit_for_usage_type(UsageType.LLM_COST, True, _TENANT)
                == CLOUD_TRIAL.allowances[UsageType.LLM_COST].limit
            )
            assert (
                get_limit_for_usage_type(UsageType.LLM_COST, False, _TENANT)
                == CLOUD_PAID.allowances[UsageType.LLM_COST].limit
            )

    def test_override_replaces_the_policy_amount(self) -> None:
        overrides = TenantUsageLimitOverrides(
            tenant_id=_TENANT, llm_cost_cents_trial=5000
        )
        with patch.object(
            usage_limits,
            "fetch_versioned_implementation",
            return_value=lambda _tenant_id: overrides,
        ):
            # Trial field set: the override is the new total, not an addition.
            assert get_limit_for_usage_type(UsageType.LLM_COST, True, _TENANT) == 5000
            # Paid field unset: the paid policy still applies.
            assert (
                get_limit_for_usage_type(UsageType.LLM_COST, False, _TENANT)
                == CLOUD_PAID.allowances[UsageType.LLM_COST].limit
            )

    def test_override_can_lift_the_limit(self) -> None:
        with patch.object(usage_limits, "_get_tenant_override", return_value=NO_LIMIT):
            assert (
                get_limit_for_usage_type(UsageType.CHUNKS_INDEXED, True, _TENANT)
                == NO_LIMIT
            )

    def test_type_without_allowance_is_unlimited(self) -> None:
        empty = LimitPolicy(name=LimitPolicyName.CLOUD_TRIAL, allowances={})
        with (
            patch.object(usage_limits, "policy_for_plan", return_value=empty),
            patch.object(usage_limits, "_get_tenant_override") as lookup,
        ):
            assert (
                get_limit_for_usage_type(UsageType.LLM_COST, True, _TENANT) == NO_LIMIT
            )
            lookup.assert_not_called()

    def test_no_tenant_means_policy_amount_without_lookup(self) -> None:
        with patch.object(usage_limits, "_get_tenant_override") as lookup:
            get_limit_for_usage_type(UsageType.API_CALLS, True, None)
            lookup.assert_not_called()

    def test_failed_override_lookup_falls_back_to_policy(self) -> None:
        with patch.object(
            usage_limits,
            "fetch_versioned_implementation",
            side_effect=RuntimeError("control plane down"),
        ):
            assert (
                get_limit_for_usage_type(UsageType.API_CALLS, False, _TENANT)
                == CLOUD_PAID.allowances[UsageType.API_CALLS].limit
            )


def _over(
    usage_type: UsageType,
    current: float,
    limit: float,
    period: UsagePeriod | None = None,
) -> MagicMock:
    return MagicMock(
        side_effect=UsageLimitExceededError(usage_type, current, limit, period)
    )


def _trial_week() -> UsagePeriod:
    """A 7-day trial period that ends in three days."""
    end = datetime.now(timezone.utc) + timedelta(days=3)
    return UsagePeriod(
        anchor=WindowAnchor.TENANT_START, start=end - timedelta(days=7), end=end
    )


class TestCheckUsageAndRaise:
    def test_disabled_does_nothing(self) -> None:
        with (
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", False),
            patch.object(usage_limits, "is_tenant_on_trial_fn") as trial,
        ):
            check_usage_and_raise(MagicMock(), UsageType.LLM_COST, _TENANT)
            trial.assert_not_called()

    def test_type_the_policy_does_not_list_is_not_checked(self) -> None:
        empty = LimitPolicy(name=LimitPolicyName.CLOUD_TRIAL, allowances={})
        with (
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
            patch.object(usage_limits, "is_tenant_on_trial_fn", return_value=True),
            patch.object(usage_limits, "policy_for_plan", return_value=empty),
            patch.object(usage_limits, "check_usage_limit") as read,
        ):
            check_usage_and_raise(MagicMock(), UsageType.LLM_COST, _TENANT)
            read.assert_not_called()

    def test_unlimited_skips_the_usage_read(self) -> None:
        with (
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
            patch.object(usage_limits, "is_tenant_on_trial_fn", return_value=True),
            patch.object(
                usage_limits, "get_limit_for_usage_type", return_value=NO_LIMIT
            ),
            patch.object(usage_limits, "check_usage_limit") as read,
        ):
            check_usage_and_raise(MagicMock(), UsageType.LLM_COST, _TENANT)
            read.assert_not_called()

    def test_pending_amount_reaches_the_counter_check(self) -> None:
        session = MagicMock()
        with (
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
            patch.object(usage_limits, "is_tenant_on_trial_fn", return_value=False),
            patch.object(usage_limits, "get_limit_for_usage_type", return_value=10),
            patch.object(usage_limits, "check_usage_limit") as read,
        ):
            check_usage_and_raise(
                session, UsageType.API_CALLS, _TENANT, pending_amount=1
            )
            read.assert_called_once_with(
                db_session=session,
                usage_type=UsageType.API_CALLS,
                limit=10,
                pending_amount=1,
                period=ANY,
            )

    @pytest.mark.parametrize(
        ("usage_type", "is_trial", "current", "limit", "expected"),
        [
            (
                UsageType.LLM_COST,
                True,
                3250.0,
                3200.0,
                "LLM usage limit exceeded for trial account. Current cost: $32.50, "
                "Limit: $32.00 per week. Please use your own LLM API key, upgrade "
                "your plan, or wait for the next billing period (1 week).",
            ),
            (
                UsageType.CHUNKS_INDEXED,
                False,
                4_000_001.0,
                4_000_000.0,
                "Document indexing limit exceeded for paid account. Indexed: 4000001 "
                "chunks, Limit: 4000000 per week. Please upgrade your plan or wait "
                "for the next billing period.",
            ),
            (
                UsageType.API_CALLS,
                True,
                1.0,
                0.0,
                "API access is not available on trial accounts. Please upgrade to a "
                "paid plan to use the API and chat widget.",
            ),
            (
                UsageType.API_CALLS,
                False,
                40001.0,
                40000.0,
                "API call limit exceeded for paid account. Calls: 40001, Limit: 40000 "
                "per week. Please upgrade your plan or wait for the next billing period.",
            ),
            (
                UsageType.NON_STREAMING_API_CALLS,
                False,
                161.0,
                160.0,
                "Non-streaming API call limit exceeded for paid account. Calls: 161, "
                "Limit: 160 per week. Please upgrade your plan or wait for the next "
                "billing period.",
            ),
        ],
    )
    def test_over_the_limit_raises_429_with_the_known_wording(
        self,
        usage_type: UsageType,
        is_trial: bool,
        current: float,
        limit: float,
        expected: str,
    ) -> None:
        with (
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
            patch.object(usage_limits, "is_tenant_on_trial_fn", return_value=is_trial),
            patch.object(
                usage_limits, "get_limit_for_usage_type", return_value=int(limit)
            ),
            patch.object(
                usage_limits, "check_usage_limit", _over(usage_type, current, limit)
            ),
            pytest.raises(OnyxError) as exc_info,
        ):
            check_usage_and_raise(MagicMock(), usage_type, _TENANT)
        assert exc_info.value.error_code == OnyxErrorCode.RATE_LIMITED
        assert exc_info.value.detail == expected

    def test_the_429_names_the_limit_and_when_it_resets(self) -> None:
        """The banner shows the reset in the user's time zone from the body,
        and clients read Retry-After. Cloud sends no event."""
        period = _trial_week()
        assert period.end is not None
        with (
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
            patch.object(usage_limits, "is_tenant_on_trial_fn", return_value=True),
            patch.object(usage_limits, "get_limit_for_usage_type", return_value=3200),
            patch.object(
                usage_limits,
                "check_usage_limit",
                _over(UsageType.LLM_COST, 3300.0, 3200.0, period),
            ),
            patch.object(usage_limits, "mt_cloud_telemetry") as telemetry,
            pytest.raises(OnyxError) as exc_info,
        ):
            check_usage_and_raise(MagicMock(), UsageType.LLM_COST, _TENANT)
        error = exc_info.value
        assert error.extra is not None and error.headers is not None
        assert error.extra["limit_type"] == UsageType.LLM_COST.value
        assert error.extra["scope"] == LimitScope.TENANT.value
        assert error.extra["policy"] == LimitPolicyName.CLOUD_TRIAL.value
        assert error.extra["reset_at"] == period.end.isoformat()
        retry_after = error.extra["retry_after_seconds"]
        assert isinstance(retry_after, int) and 1 <= retry_after <= 3 * 24 * 3600
        assert abs(int(error.headers["Retry-After"]) - retry_after) <= 1
        telemetry.assert_not_called()

    def test_a_limit_without_a_period_end_has_no_reset(self) -> None:
        with (
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
            patch.object(usage_limits, "is_tenant_on_trial_fn", return_value=True),
            patch.object(usage_limits, "get_limit_for_usage_type", return_value=3200),
            patch.object(
                usage_limits,
                "check_usage_limit",
                _over(UsageType.LLM_COST, 3300.0, 3200.0),
            ),
            pytest.raises(OnyxError) as exc_info,
        ):
            check_usage_and_raise(MagicMock(), UsageType.LLM_COST, _TENANT)
        assert exc_info.value.extra is not None
        assert "reset_at" not in exc_info.value.extra
        assert exc_info.value.headers is None


_VERTEX = "vertex_ai"
_ONYX_SERVICE_ACCOUNT = '{"client_email": "onyx@playground"}'


class TestIsOnyxManagedProvider:
    @pytest.mark.parametrize(
        ("playground", "provider", "api_key", "custom_config", "managed"),
        [
            (False, "openai", "onyx-key", None, True),
            (False, "openai", "customer-key", None, False),
            # Onyx's Vertex service account counts on the playground only.
            (True, _VERTEX, None, {"vertex_credentials": _ONYX_SERVICE_ACCOUNT}, True),
            (
                False,
                _VERTEX,
                None,
                {"vertex_credentials": _ONYX_SERVICE_ACCOUNT},
                False,
            ),
            # The tenant's own service account, or another provider carrying
            # the same string, is not Onyx's Vertex.
            (
                True,
                _VERTEX,
                None,
                {"vertex_credentials": '{"client_email": "x"}'},
                False,
            ),
            (
                True,
                "bedrock",
                None,
                {"vertex_credentials": _ONYX_SERVICE_ACCOUNT},
                False,
            ),
            (True, _VERTEX, None, None, False),
        ],
    )
    def test_keys_everywhere_and_onyx_vertex_on_the_playground(
        self,
        playground: bool,
        provider: str,
        api_key: str | None,
        custom_config: dict[str, str] | None,
        managed: bool,
    ) -> None:
        with (
            patch.object(usage_limits, "IS_PLAYGROUND", playground),
            patch.object(usage_limits, "_ONYX_MANAGED_API_KEYS", {"onyx-key"}),
            patch.object(
                usage_limits, "VERTEXAI_DEFAULT_CREDENTIALS", _ONYX_SERVICE_ACCOUNT
            ),
        ):
            assert (
                usage_limits.is_onyx_managed_provider(provider, api_key, custom_config)
                is managed
            )

    def test_without_onyx_vertex_credentials_no_vertex_is_managed(self) -> None:
        with (
            patch.object(usage_limits, "IS_PLAYGROUND", True),
            patch.object(usage_limits, "VERTEXAI_DEFAULT_CREDENTIALS", None),
        ):
            assert not usage_limits.is_onyx_managed_provider(
                _VERTEX, None, {"vertex_credentials": _ONYX_SERVICE_ACCOUNT}
            )


class TestCheckLlmCostLimitForProvider:
    def test_onyx_vertex_checks_current_usage_on_the_playground(self) -> None:
        session = MagicMock()
        with (
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
            patch.object(usage_limits, "IS_PLAYGROUND", True),
            patch.object(
                usage_limits, "VERTEXAI_DEFAULT_CREDENTIALS", _ONYX_SERVICE_ACCOUNT
            ),
            patch.object(usage_limits, "check_usage_and_raise") as check,
        ):
            check_llm_cost_limit_for_provider(
                session,
                _TENANT,
                None,
                provider=_VERTEX,
                custom_config={"vertex_credentials": _ONYX_SERVICE_ACCOUNT},
            )
            check.assert_called_once()

    def test_own_key_is_exempt(self) -> None:
        with (
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
            patch.object(usage_limits, "_ONYX_MANAGED_API_KEYS", {"onyx-key"}),
            patch.object(usage_limits, "check_usage_and_raise") as check,
        ):
            check_llm_cost_limit_for_provider(MagicMock(), _TENANT, "customer-key")
            check.assert_not_called()

    def test_managed_key_checks_current_usage(self) -> None:
        session = MagicMock()
        with (
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
            patch.object(usage_limits, "_ONYX_MANAGED_API_KEYS", {"onyx-key"}),
            patch.object(usage_limits, "check_usage_and_raise") as check,
        ):
            check_llm_cost_limit_for_provider(session, _TENANT, "onyx-key")
            check.assert_called_once_with(
                db_session=session,
                usage_type=UsageType.LLM_COST,
                tenant_id=_TENANT,
                pending_amount=0,
            )


_START = datetime(2026, 11, 25, 14, 7, tzinfo=timezone.utc)  # a Wednesday afternoon


@pytest.fixture(autouse=True)
def _empty_trial_start_warnings() -> Generator[None, None, None]:
    """Every test starts with no recorded warnings and leaves none behind:
    period_for records one whenever the trial start is missing."""
    with patch.dict(usage_limits._trial_start_warned_at, {}, clear=True):
        yield


class TestPeriodFor:
    def test_calendar_week_runs_monday_to_monday(self) -> None:
        now = datetime(2026, 11, 27, 9, 0, tzinfo=timezone.utc)
        week = LimitWindow(anchor=WindowAnchor.CALENDAR, length_seconds=604_800)
        monday = datetime(2026, 11, 23, tzinfo=timezone.utc)
        assert period_for(week, "t", now) == UsagePeriod(
            anchor=WindowAnchor.CALENDAR, start=monday, end=monday + timedelta(days=7)
        )

    def test_calendar_day_is_honoured(self) -> None:
        day = LimitWindow(anchor=WindowAnchor.CALENDAR, length_seconds=86_400)
        now = datetime(2026, 11, 27, 9, 0, tzinfo=timezone.utc)
        midnight = datetime(2026, 11, 27, tzinfo=timezone.utc)
        assert period_for(day, "t", now) == UsagePeriod(
            anchor=WindowAnchor.CALENDAR,
            start=midnight,
            end=midnight + timedelta(days=1),
        )

    @pytest.mark.parametrize(
        ("elapsed", "window_number"),
        [
            (timedelta(0), 0),
            (timedelta(days=6, hours=23, minutes=59), 0),
            (timedelta(days=7), 1),
            (timedelta(days=13, hours=23), 1),
            (timedelta(days=14), 2),
        ],
    )
    def test_tenant_week_counts_seven_days_from_the_trial_start(
        self, elapsed: timedelta, window_number: int
    ) -> None:
        block_start = _START + timedelta(days=7 * window_number)
        with patch.object(usage_limits, "tenant_trial_start_fn", return_value=_START):
            assert period_for(TENANT_WEEK, "t", _START + elapsed) == UsagePeriod(
                anchor=WindowAnchor.TENANT_START,
                start=block_start,
                end=block_start + timedelta(days=7),
            )

    def test_whole_trial_is_one_period_that_never_ends(self) -> None:
        with patch.object(usage_limits, "tenant_trial_start_fn", return_value=_START):
            assert period_for(
                WHOLE_TRIAL, "t", _START + timedelta(days=20)
            ) == UsagePeriod(anchor=WindowAnchor.TENANT_START, start=_START)

    @pytest.mark.parametrize(
        "start",
        [None, _START.replace(tzinfo=None), _START + timedelta(days=1)],
        ids=["missing", "naive", "in_the_future"],
    )
    def test_invalid_trial_start_falls_back_to_the_calendar_week(
        self, start: datetime | None
    ) -> None:
        monday = datetime(2026, 11, 23, tzinfo=timezone.utc)
        with (
            patch.object(usage_limits, "tenant_trial_start_fn", return_value=start),
            patch("onyx.db.usage.USAGE_LIMIT_WINDOW_SECONDS", 604_800),
        ):
            assert period_for(TENANT_WEEK, "t", _START) == UsagePeriod(
                anchor=WindowAnchor.CALENDAR,
                start=monday,
                end=monday + timedelta(days=7),
            )


class TestLengthWithoutATrialStart:
    def test_falls_back_to_calendar_periods_of_its_own_length(self) -> None:
        """A one-day limit counted from the trial start falls back to calendar
        days, not calendar weeks."""
        one_day = LimitWindow(anchor=WindowAnchor.TENANT_START, length_seconds=86_400)
        midnight = datetime(2026, 11, 25, tzinfo=timezone.utc)
        with patch.object(usage_limits, "tenant_trial_start_fn", return_value=None):
            assert period_for(one_day, "t", _START) == UsagePeriod(
                anchor=WindowAnchor.CALENDAR,
                start=midnight,
                end=midnight + timedelta(days=1),
            )


class TestWholeTrialWithoutATrialStart:
    @pytest.mark.parametrize(
        "start",
        [None, _START.replace(tzinfo=None), _START + timedelta(days=30)],
        ids=["missing", "naive", "in_the_future"],
    )
    def test_counts_in_one_period_that_never_ends(self, start: datetime | None) -> None:
        """A whole-trial limit must not reset weekly when the trial start is
        missing: every week lands in the same period."""
        with patch.object(usage_limits, "tenant_trial_start_fn", return_value=start):
            this_week = period_for(WHOLE_TRIAL, "t", _START)
            weeks_later = period_for(WHOLE_TRIAL, "t", _START + timedelta(days=20))
        assert this_week == weeks_later
        assert this_week.end is None


class TestPlayground:
    def test_policy_splits_cost_weekly_and_counts_chunks_for_the_whole_trial(
        self,
    ) -> None:
        assert PLAYGROUND.allowances[UsageType.LLM_COST].window == TENANT_WEEK
        assert PLAYGROUND.allowances[UsageType.CHUNKS_INDEXED].window == WHOLE_TRIAL
        assert UsageType.API_CALLS not in PLAYGROUND.allowances
        assert UsageType.NON_STREAMING_API_CALLS not in PLAYGROUND.allowances

    def test_every_tenant_is_held_to_the_playground_policy(self) -> None:
        with patch.object(usage_limits, "IS_PLAYGROUND", True):
            assert policy_for_plan(True) is PLAYGROUND
            assert policy_for_plan(False) is PLAYGROUND

    def test_check_skips_the_billing_lookup(self) -> None:
        with (
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
            patch.object(usage_limits, "IS_PLAYGROUND", True),
            patch.object(usage_limits, "is_tenant_on_trial_fn") as billing,
            patch.object(usage_limits, "check_usage_limit"),
        ):
            check_usage_and_raise(MagicMock(), UsageType.LLM_COST, _TENANT)
            billing.assert_not_called()

    def test_api_calls_are_not_limited(self) -> None:
        with (
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
            patch.object(usage_limits, "IS_PLAYGROUND", True),
            patch.object(usage_limits, "check_usage_limit") as read,
        ):
            check_usage_and_raise(
                MagicMock(), UsageType.API_CALLS, _TENANT, pending_amount=1
            )
            read.assert_not_called()

    def test_cost_is_read_from_the_current_tenant_week_row(self) -> None:
        session = MagicMock()
        with (
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
            patch.object(usage_limits, "IS_PLAYGROUND", True),
            patch.object(usage_limits, "tenant_trial_start_fn", return_value=_START),
            patch.object(usage_limits, "check_usage_limit") as read,
        ):
            check_usage_and_raise(session, UsageType.LLM_COST, _TENANT)
        period = read.call_args.kwargs["period"]
        assert period.anchor == WindowAnchor.TENANT_START
        assert period.start >= _START
        assert (period.start - _START) % timedelta(days=7) == timedelta(0)
        assert period.end == period.start + timedelta(days=7)
        assert (
            read.call_args.kwargs["limit"]
            == PLAYGROUND.allowances[UsageType.LLM_COST].limit
        )


class TestRecordUsage:
    def test_cloud_adds_to_the_calendar_week_row(self) -> None:
        session = MagicMock()
        with (
            patch.object(usage_limits, "_INCREMENT_POLICY", CLOUD_TRIAL),
            patch.object(usage_limits.tenant_usage_db, "increment_usage") as add,
            patch.object(usage_limits, "is_tenant_on_trial_fn") as billing,
        ):
            record_usage(session, UsageType.LLM_COST, 12.5, _TENANT)
        billing.assert_not_called()
        add.assert_called_once_with(
            session,
            UsageType.LLM_COST,
            12.5,
            period_for(CALENDAR_WEEK, _TENANT),
        )

    def test_playground_adds_to_the_same_row_the_check_reads(self) -> None:
        now = _START + timedelta(days=9)
        with (
            patch.object(usage_limits, "_INCREMENT_POLICY", PLAYGROUND),
            patch.object(usage_limits, "tenant_trial_start_fn", return_value=_START),
            patch.object(usage_limits.tenant_usage_db, "increment_usage") as add,
            patch.object(usage_limits, "datetime") as clock,
        ):
            clock.now.return_value = now
            record_usage(MagicMock(), UsageType.LLM_COST, 1, _TENANT)
        assert add.call_args.args[3] == UsagePeriod(
            anchor=WindowAnchor.TENANT_START,
            start=_START + timedelta(days=7),
            end=_START + timedelta(days=14),
        )

    def test_type_the_policy_does_not_list_uses_the_default_row(self) -> None:
        with (
            patch.object(usage_limits, "_INCREMENT_POLICY", PLAYGROUND),
            patch.object(usage_limits.tenant_usage_db, "increment_usage") as add,
        ):
            record_usage(MagicMock(), UsageType.API_CALLS, 1, _TENANT)
        assert add.call_args.args[3] is None


class TestPlaygroundOverrides:
    def test_override_from_the_control_plane_replaces_the_amount(self) -> None:
        with (
            patch.object(usage_limits, "IS_PLAYGROUND", True),
            patch.object(usage_limits, "tenant_limit_override_fn", return_value=15000),
            patch.object(usage_limits, "_get_tenant_override") as legacy,
        ):
            assert get_limit_for_usage_type(UsageType.LLM_COST, True, _TENANT) == 15000
        legacy.assert_not_called()

    def test_no_override_means_the_playground_amount(self) -> None:
        with (
            patch.object(usage_limits, "IS_PLAYGROUND", True),
            patch.object(usage_limits, "tenant_limit_override_fn", return_value=None),
        ):
            assert (
                get_limit_for_usage_type(UsageType.CHUNKS_INDEXED, True, _TENANT)
                == PLAYGROUND.allowances[UsageType.CHUNKS_INDEXED].limit
            )

    def test_cloud_never_reads_the_playground_source(self) -> None:
        with (
            patch.object(usage_limits, "IS_PLAYGROUND", False),
            patch.object(usage_limits, "tenant_limit_override_fn") as playground,
            patch.object(usage_limits, "_get_tenant_override", return_value=None),
        ):
            get_limit_for_usage_type(UsageType.LLM_COST, True, _TENANT)
        playground.assert_not_called()


class TestMissingTrialStartWarning:
    def test_warns_once_an_hour_per_tenant(self) -> None:
        with (
            patch.object(usage_limits, "tenant_trial_start_fn", return_value=None),
            patch.object(usage_limits, "logger") as log,
            patch.object(usage_limits.time, "monotonic", side_effect=[0, 10, 10, 4000]),
        ):
            period_for(TENANT_WEEK, "t1", _START)
            period_for(TENANT_WEEK, "t1", _START)
            period_for(TENANT_WEEK, "t2", _START)
            period_for(TENANT_WEEK, "t1", _START)
        warned = [c.args[1] for c in log.warning.call_args_list]
        assert warned == ["t1", "t2", "t1"]


_USER = UUID("00000000-0000-0000-0000-000000000001")


class TestImageGenerationsPerUser:
    """The playground allows each user 5 chat images for the whole trial,
    counted from the images their chats already generated."""

    def test_the_playground_limits_images_per_user_by_counting_rows(self) -> None:
        allowance = PLAYGROUND.allowances[UsageType.IMAGE_GENERATIONS]
        assert allowance.scope == LimitScope.USER
        assert allowance.measure == LimitMeasure.DERIVED
        assert allowance.window is None
        assert UsageType.IMAGE_GENERATIONS not in CLOUD_TRIAL.allowances
        assert UsageType.IMAGE_GENERATIONS not in CLOUD_PAID.allowances

    def test_a_counter_cannot_count_one_user(self) -> None:
        with pytest.raises(ValueError):
            Allowance(limit=5, scope=LimitScope.USER, window=CALENDAR_WEEK)

    def test_a_derived_count_cannot_have_a_window_yet(self) -> None:
        with pytest.raises(ValueError):
            Allowance(limit=5, measure=LimitMeasure.DERIVED, window=CALENDAR_WEEK)

    @pytest.mark.parametrize(
        ("playground", "enabled", "limited"),
        [(True, True, True), (False, True, False), (True, False, False)],
    )
    def test_only_the_playground_limits_images(
        self, playground: bool, enabled: bool, limited: bool
    ) -> None:
        with (
            patch.object(usage_limits, "IS_PLAYGROUND", playground),
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", enabled),
        ):
            assert (
                usage_limits.is_usage_type_limited(UsageType.IMAGE_GENERATIONS)
                is limited
            )

    @pytest.mark.parametrize(("used", "refused"), [(4, False), (5, True)])
    def test_refuses_the_image_after_the_fifth(self, used: int, refused: bool) -> None:
        with (
            patch.object(usage_limits, "IS_PLAYGROUND", True),
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
            patch.object(usage_limits, "tenant_limit_override_fn", return_value=None),
            patch.object(usage_limits, "mt_cloud_telemetry"),
            patch.object(usage_limits, "get_cache_backend"),
            patch.object(
                usage_limits.tenant_usage_db,
                "count_generated_images",
                return_value=used,
            ) as count,
        ):
            limit = PLAYGROUND.allowances[UsageType.IMAGE_GENERATIONS].limit
            call = partial(
                check_usage_and_raise,
                MagicMock(),
                UsageType.IMAGE_GENERATIONS,
                "t",
                pending_amount=1,
                user_id=_USER,
            )
            if refused and used >= limit:
                with pytest.raises(OnyxError) as exc_info:
                    call()
                assert exc_info.value.error_code == OnyxErrorCode.RATE_LIMITED
                assert "used your image allowance" in exc_info.value.detail
            else:
                call()
        count.assert_called_once_with(ANY, _USER)

    def test_a_request_without_a_user_is_not_counted(self) -> None:
        with (
            patch.object(usage_limits, "IS_PLAYGROUND", True),
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
            patch.object(
                usage_limits.tenant_usage_db, "count_generated_images"
            ) as count,
        ):
            check_usage_and_raise(
                MagicMock(), UsageType.IMAGE_GENERATIONS, "t", pending_amount=1
            )
        count.assert_not_called()

    def test_cloud_neither_looks_up_billing_nor_counts(self) -> None:
        with (
            patch.object(usage_limits, "IS_PLAYGROUND", False),
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
            patch.object(usage_limits, "is_tenant_on_trial_fn") as billing,
            patch.object(
                usage_limits.tenant_usage_db, "count_generated_images"
            ) as count,
        ):
            check_usage_and_raise(
                MagicMock(),
                UsageType.IMAGE_GENERATIONS,
                "t",
                pending_amount=1,
                user_id=_USER,
            )
        billing.assert_not_called()
        count.assert_not_called()

    def test_adding_usage_writes_nothing_for_a_derived_count(self) -> None:
        with (
            patch.object(usage_limits, "_INCREMENT_POLICY", PLAYGROUND),
            patch.object(usage_limits.tenant_usage_db, "increment_usage") as add,
        ):
            record_usage(MagicMock(), UsageType.IMAGE_GENERATIONS, 1, "t")
        add.assert_not_called()


class TestPlaygroundRefusals:
    """The sentence a playground user reads, and the events a refusal sends."""

    @pytest.fixture
    def refused(self) -> Generator[tuple[MagicMock, MagicMock], None, None]:
        """A playground tenant with nothing overridden. Yields the analytics
        and cache mocks; the cache says the first refusal is the first."""
        cache = MagicMock()
        cache.set_if_absent.side_effect = [True, False, False]
        with (
            patch.object(usage_limits, "IS_PLAYGROUND", True),
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
            patch.object(usage_limits, "tenant_limit_override_fn", return_value=None),
            patch.object(usage_limits, "tenant_trial_start_fn", return_value=None),
            patch.object(usage_limits, "mt_cloud_telemetry") as telemetry,
            patch.object(usage_limits, "get_cache_backend", return_value=cache),
        ):
            yield telemetry, cache

    def _refuse(self, usage_type: UsageType, period: UsagePeriod) -> OnyxError:
        with (
            patch.object(
                usage_limits,
                "check_usage_limit",
                _over(usage_type, 5001.0, 5000.0, period),
            ),
            pytest.raises(OnyxError) as exc_info,
        ):
            check_usage_and_raise(MagicMock(), usage_type, _TENANT)
        return exc_info.value

    @pytest.mark.usefixtures("refused")
    def test_the_cost_sentence_says_when_chat_opens_again(self) -> None:
        period = _trial_week()
        assert period.end is not None
        error = self._refuse(UsageType.LLM_COST, period)
        assert error.detail == (
            "Your team has used this trial week's allowance. Your messages are "
            "not lost: chat opens again when the next trial week starts, or "
            "talk to sales to lift it now."
        )
        assert error.extra is not None
        assert error.extra["policy"] == LimitPolicyName.PLAYGROUND.value
        assert error.extra["reset_at"] == period.end.isoformat()

    @pytest.mark.usefixtures("refused")
    def test_the_indexing_sentence_has_no_reset(self) -> None:
        whole_trial = UsagePeriod(
            anchor=WindowAnchor.TENANT_START,
            start=datetime(2026, 11, 25, tzinfo=timezone.utc),
        )
        error = self._refuse(UsageType.CHUNKS_INDEXED, whole_trial)
        assert error.detail == (
            "Your team has used the playground's indexing allowance for this "
            "trial. What is already indexed stays searchable. Talk to sales to "
            "raise it."
        )
        assert error.extra is not None
        assert "reset_at" not in error.extra
        assert error.headers is None

    def test_each_refusal_sends_an_event_and_the_first_one_more(
        self, refused: tuple[MagicMock, MagicMock]
    ) -> None:
        telemetry, cache = refused
        period = _trial_week()
        assert period.end is not None
        for _ in range(3):
            self._refuse(UsageType.LLM_COST, period)
        assert [call.args[2] for call in telemetry.call_args_list] == [
            MilestoneRecordType.USAGE_LIMIT_REFUSED,
            MilestoneRecordType.USAGE_LIMIT_ENTERED,
            MilestoneRecordType.USAGE_LIMIT_REFUSED,
            MilestoneRecordType.USAGE_LIMIT_REFUSED,
        ]
        tenant, subject, _, properties = telemetry.call_args_list[0].args
        assert (tenant, subject) == (_TENANT, _TENANT)
        assert properties["limit_type"] == UsageType.LLM_COST.value
        assert (properties["used"], properties["allowed"]) == (5001.0, 5000.0)
        assert properties["reset_at"] == period.end.isoformat()
        key = cache.set_if_absent.call_args.args[0]
        assert key == (
            f"usage_limit_entered:{UsageType.LLM_COST.value}:tenant:"
            f"{period.start.isoformat()}"
        )
        assert 1 <= cache.set_if_absent.call_args.kwargs["ex"] <= 3 * 24 * 3600

    def test_a_per_user_refusal_is_the_users_event(
        self, refused: tuple[MagicMock, MagicMock]
    ) -> None:
        telemetry, cache = refused
        with (
            patch.object(
                usage_limits.tenant_usage_db, "count_generated_images", return_value=5
            ),
            pytest.raises(OnyxError),
        ):
            check_usage_and_raise(
                MagicMock(),
                UsageType.IMAGE_GENERATIONS,
                _TENANT,
                pending_amount=1,
                user_id=_USER,
            )
        assert telemetry.call_args_list[0].args[1] == str(_USER)
        key, _ = cache.set_if_absent.call_args.args
        assert (
            key
            == f"usage_limit_entered:{UsageType.IMAGE_GENERATIONS.value}:{_USER}:trial"
        )
        # A whole-trial limit never resets, so the key outlives the trial.
        assert cache.set_if_absent.call_args.kwargs["ex"] == 30 * 24 * 3600

    def test_a_cache_outage_keeps_the_refusal(
        self, refused: tuple[MagicMock, MagicMock]
    ) -> None:
        telemetry, cache = refused
        cache.set_if_absent.side_effect = RuntimeError("cache down")
        error = self._refuse(UsageType.LLM_COST, _trial_week())
        assert error.error_code == OnyxErrorCode.RATE_LIMITED
        assert [call.args[2] for call in telemetry.call_args_list] == [
            MilestoneRecordType.USAGE_LIMIT_REFUSED
        ]


class TestMessagesPerUser:
    @pytest.mark.parametrize("playground", [True, False])
    def test_only_the_playground_limits_messages(self, playground: bool) -> None:
        with (
            patch.object(usage_limits, "IS_PLAYGROUND", playground),
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
        ):
            assert usage_limits.is_usage_type_limited(UsageType.MESSAGES) is playground

    @pytest.mark.parametrize("refused", [False, True])
    def test_refuses_the_message_past_the_limit(self, refused: bool) -> None:
        """With the question pending, the last allowed message goes through
        and the one after it is refused."""
        limit = PLAYGROUND.allowances[UsageType.MESSAGES].limit
        sent = limit if refused else limit - 1
        with (
            patch.object(usage_limits, "IS_PLAYGROUND", True),
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
            patch.object(usage_limits, "tenant_limit_override_fn", return_value=None),
            patch.object(usage_limits, "mt_cloud_telemetry"),
            patch.object(usage_limits, "get_cache_backend"),
            patch.object(
                usage_limits.tenant_usage_db, "count_user_messages", return_value=sent
            ) as count,
        ):
            call = partial(
                check_usage_and_raise,
                MagicMock(),
                UsageType.MESSAGES,
                "t",
                pending_amount=1,
                user_id=_USER,
            )
            if refused:
                with pytest.raises(OnyxError) as exc_info:
                    call()
                assert exc_info.value.error_code == OnyxErrorCode.RATE_LIMITED
                assert exc_info.value.detail == (
                    "You've reached the playground's message limit for this trial. "
                    "Talk to sales to raise it."
                )
                assert exc_info.value.extra is not None
                assert exc_info.value.extra["scope"] == LimitScope.USER.value
            else:
                call()
        count.assert_called_once_with(ANY, _USER)

    @pytest.mark.parametrize("refused", [False, True])
    def test_a_saved_question_counts_with_nothing_pending(self, refused: bool) -> None:
        """A queued question is saved before its check, so it is in the count
        and the check adds nothing: the last allowed one passes, one more is
        refused."""
        limit = PLAYGROUND.allowances[UsageType.MESSAGES].limit
        saved = limit + 1 if refused else limit
        with (
            patch.object(usage_limits, "IS_PLAYGROUND", True),
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
            patch.object(usage_limits, "tenant_limit_override_fn", return_value=None),
            patch.object(usage_limits, "mt_cloud_telemetry"),
            patch.object(usage_limits, "get_cache_backend"),
            patch.object(
                usage_limits.tenant_usage_db, "count_user_messages", return_value=saved
            ),
        ):
            call = partial(
                check_usage_and_raise,
                MagicMock(),
                UsageType.MESSAGES,
                "t",
                user_id=_USER,
            )
            if refused:
                with pytest.raises(OnyxError):
                    call()
            else:
                call()

    def test_nobody_to_count_for_is_not_checked(self) -> None:
        with (
            patch.object(usage_limits, "IS_PLAYGROUND", True),
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
            patch.object(usage_limits.tenant_usage_db, "count_user_messages") as count,
        ):
            check_usage_and_raise(
                MagicMock(), UsageType.MESSAGES, "t", pending_amount=1, user_id=None
            )
        count.assert_not_called()


class TestDeepResearchRunsPerUser:
    @pytest.mark.parametrize("playground", [True, False])
    def test_only_the_playground_limits_runs(self, playground: bool) -> None:
        with (
            patch.object(usage_limits, "IS_PLAYGROUND", playground),
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
        ):
            assert (
                usage_limits.is_usage_type_limited(UsageType.DEEP_RESEARCH_RUNS)
                is playground
            )

    @pytest.mark.parametrize("refused", [False, True])
    def test_refuses_the_run_past_the_limit(self, refused: bool) -> None:
        limit = PLAYGROUND.allowances[UsageType.DEEP_RESEARCH_RUNS].limit
        started = limit if refused else limit - 1
        with (
            patch.object(usage_limits, "IS_PLAYGROUND", True),
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
            patch.object(usage_limits, "tenant_limit_override_fn", return_value=None),
            patch.object(usage_limits, "mt_cloud_telemetry"),
            patch.object(usage_limits, "get_cache_backend"),
            patch.object(
                usage_limits.tenant_usage_db,
                "count_deep_research_runs",
                return_value=started,
            ) as count,
        ):
            call = partial(
                check_usage_and_raise,
                MagicMock(),
                UsageType.DEEP_RESEARCH_RUNS,
                "t",
                pending_amount=1,
                user_id=_USER,
            )
            if refused:
                with pytest.raises(OnyxError) as exc_info:
                    call()
                assert exc_info.value.error_code == OnyxErrorCode.RATE_LIMITED
                assert exc_info.value.detail == (
                    "You've reached the playground's deep research limit for this "
                    "trial. Talk to sales to raise it."
                )
            else:
                call()
        count.assert_called_once_with(ANY, _USER)


class TestConnectorsPerTenant:
    @pytest.mark.parametrize("playground", [True, False])
    def test_only_the_playground_caps_connectors(self, playground: bool) -> None:
        with (
            patch.object(usage_limits, "IS_PLAYGROUND", playground),
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
        ):
            assert (
                usage_limits.is_usage_type_limited(UsageType.CONNECTORS) is playground
            )

    @pytest.mark.parametrize("refused", [False, True])
    def test_refuses_the_connector_past_the_cap(self, refused: bool) -> None:
        """A tenant count: no user is needed, and the sentence names the cap."""
        limit = PLAYGROUND.allowances[UsageType.CONNECTORS].limit
        existing = limit if refused else limit - 1
        with (
            patch.object(usage_limits, "IS_PLAYGROUND", True),
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
            patch.object(usage_limits, "tenant_limit_override_fn", return_value=None),
            patch.object(usage_limits, "mt_cloud_telemetry"),
            patch.object(usage_limits, "get_cache_backend"),
            patch.object(
                usage_limits.tenant_usage_db, "count_connectors", return_value=existing
            ) as count,
        ):
            call = partial(
                check_usage_and_raise,
                MagicMock(),
                UsageType.CONNECTORS,
                "t",
                pending_amount=1,
            )
            if refused:
                with pytest.raises(OnyxError) as exc_info:
                    call()
                assert exc_info.value.error_code == OnyxErrorCode.RATE_LIMITED
                assert exc_info.value.detail == (
                    f"Your team has reached the playground's limit of {limit} "
                    "connectors. Remove one, or talk to sales to raise it."
                )
                assert exc_info.value.extra is not None
                assert exc_info.value.extra["scope"] == LimitScope.TENANT.value
            else:
                call()
        count.assert_called_once()


class TestRefuseUsage:
    def test_a_limit_error_from_a_write_becomes_the_same_429(self) -> None:
        """A route that caught the db error gets the plan's sentence, the body
        fields and the events, as the check would have given."""
        with (
            patch.object(usage_limits, "IS_PLAYGROUND", True),
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
            patch.object(usage_limits, "mt_cloud_telemetry") as telemetry,
            patch.object(usage_limits, "get_cache_backend"),
            pytest.raises(OnyxError) as exc_info,
        ):
            usage_limits.refuse_usage(
                UsageType.CONNECTORS,
                UsageLimitExceededError(UsageType.CONNECTORS, 6, 5),
                "t",
            )
        assert exc_info.value.error_code == OnyxErrorCode.RATE_LIMITED
        assert exc_info.value.detail == (
            "Your team has reached the playground's limit of 5 connectors. "
            "Remove one, or talk to sales to raise it."
        )
        assert exc_info.value.extra is not None
        assert exc_info.value.extra["limit_type"] == UsageType.CONNECTORS.value
        telemetry.assert_called()


class TestCheckConnectorCap:
    def test_a_kind_the_count_leaves_out_is_refused_on_the_playground(self) -> None:
        """The exclusions are for pairs Onyx creates itself; an admin picking
        one of those kinds would get round the cap."""
        with (
            patch.object(usage_limits, "IS_PLAYGROUND", True),
            patch.object(usage_limits, "check_usage_and_raise") as check,
            pytest.raises(OnyxError) as exc_info,
        ):
            usage_limits.check_connector_cap(
                MagicMock(), "t", DocumentSource.FILE, ProcessingMode.RAW_BINARY
            )
        assert exc_info.value.error_code == OnyxErrorCode.PLAYGROUND_RESTRICTED
        check.assert_not_called()

    def test_a_counted_kind_is_checked_against_the_cap(self) -> None:
        with (
            patch.object(usage_limits, "IS_PLAYGROUND", True),
            patch.object(usage_limits, "check_usage_and_raise") as check,
        ):
            usage_limits.check_connector_cap(
                MagicMock(), "t", DocumentSource.FILE, ProcessingMode.REGULAR
            )
        assert check.call_args.kwargs["usage_type"] == UsageType.CONNECTORS
        assert check.call_args.kwargs["pending_amount"] == 1

    def test_off_the_playground_nothing_is_checked(self) -> None:
        with (
            patch.object(usage_limits, "IS_PLAYGROUND", False),
            patch.object(usage_limits, "check_usage_and_raise") as check,
        ):
            usage_limits.check_connector_cap(
                MagicMock(), "t", DocumentSource.FILE, ProcessingMode.RAW_BINARY
            )
        check.assert_not_called()


class TestPlaygroundCap:
    def test_the_tenants_limit_with_its_override(self) -> None:
        with (
            patch.object(usage_limits, "IS_PLAYGROUND", True),
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
            patch.object(usage_limits, "tenant_limit_override_fn", return_value=8),
        ):
            assert usage_limits.playground_cap(UsageType.CONNECTORS, "t") == 8

    def test_none_off_the_playground_or_when_unlimited(self) -> None:
        with (
            patch.object(usage_limits, "IS_PLAYGROUND", False),
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
        ):
            assert usage_limits.playground_cap(UsageType.CONNECTORS, "t") is None
        with (
            patch.object(usage_limits, "IS_PLAYGROUND", True),
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
            patch.object(
                usage_limits, "tenant_limit_override_fn", return_value=NO_LIMIT
            ),
        ):
            assert usage_limits.playground_cap(UsageType.CONNECTORS, "t") is None
        # A type the playground does not cap.
        with (
            patch.object(usage_limits, "IS_PLAYGROUND", True),
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
        ):
            assert usage_limits.playground_cap(UsageType.API_CALLS, "t") is None


class TestLimitedUserId:
    def test_a_person_is_counted(self) -> None:
        user = MagicMock(id=_USER, email="ana@example.com", is_anonymous=False)
        assert usage_limits.limited_user_id(user) == _USER

    def test_the_anonymous_user_is_not(self) -> None:
        """One row, which the Slack bot uses for a Slack user with no account."""
        user = MagicMock(id=_USER, email="anonymous@example.com", is_anonymous=True)
        assert usage_limits.limited_user_id(user) is None

    def test_a_service_account_is_not(self) -> None:
        """An API key or a bot acts as a service account."""
        user = MagicMock(
            id=_USER, email="api_key__discord@abc.onyxapikey.ai", is_anonymous=False
        )
        assert usage_limits.limited_user_id(user) is None


class TestStoragePerTenant:
    @pytest.mark.parametrize("playground", [True, False])
    def test_only_the_playground_limits_storage(self, playground: bool) -> None:
        with (
            patch.object(usage_limits, "IS_PLAYGROUND", playground),
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
        ):
            assert (
                usage_limits.is_usage_type_limited(UsageType.STORAGE_BYTES)
                is playground
            )

    @pytest.mark.parametrize("refused", [False, True])
    def test_refuses_the_upload_past_the_limit(self, refused: bool) -> None:
        """A tenant total in bytes; the sentence names it in GB."""
        limit = PLAYGROUND.allowances[UsageType.STORAGE_BYTES].limit
        with (
            patch.object(usage_limits, "IS_PLAYGROUND", True),
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
            patch.object(usage_limits, "tenant_limit_override_fn", return_value=None),
            patch.object(usage_limits, "mt_cloud_telemetry"),
            patch.object(usage_limits, "get_cache_backend"),
            patch.object(
                usage_limits.tenant_usage_db,
                "count_stored_upload_bytes",
                return_value=limit - 10,
            ),
        ):
            call = partial(
                check_usage_and_raise,
                MagicMock(),
                UsageType.STORAGE_BYTES,
                "t",
                pending_amount=11 if refused else 10,
            )
            if refused:
                with pytest.raises(OnyxError) as exc_info:
                    call()
                assert exc_info.value.error_code == OnyxErrorCode.RATE_LIMITED
                assert exc_info.value.detail == (
                    f"Your team has used the playground's {limit / 1024**3:g} GB "
                    "of file storage. Delete files, or talk to sales to raise it."
                )
            else:
                call()


class TestCheckStorageLimit:
    def test_off_the_playground_nothing_is_checked(self) -> None:
        with (
            patch.object(usage_limits, "IS_PLAYGROUND", False),
            patch.object(usage_limits, "get_session_with_current_tenant") as session,
            patch.object(usage_limits, "check_usage_and_raise") as check,
        ):
            usage_limits.check_storage_limit("t", 100)
        session.assert_not_called()
        check.assert_not_called()

    def test_checks_the_upload_against_the_tenants_limit(self) -> None:
        with (
            patch.object(usage_limits, "IS_PLAYGROUND", True),
            patch.object(usage_limits, "get_session_with_current_tenant") as session,
            patch.object(usage_limits, "check_usage_and_raise") as check,
        ):
            usage_limits.check_storage_limit("t", 100)
        check.assert_called_once_with(
            db_session=session.return_value.__enter__.return_value,
            usage_type=UsageType.STORAGE_BYTES,
            tenant_id="t",
            pending_amount=100,
        )

    @pytest.mark.parametrize(
        ("megabytes", "expected"),
        [(2048, 2048 * 1024 * 1024), (NO_LIMIT, NO_LIMIT), (0, 0)],
    )
    def test_the_megabyte_setting_keeps_no_limit(
        self, megabytes: int, expected: int
    ) -> None:
        assert usage_limits._megabytes_as_bytes(megabytes) == expected


class TestIntegrationCaps:
    @pytest.mark.parametrize(
        "usage_type", [UsageType.MCP_SERVERS, UsageType.CUSTOM_APIS]
    )
    @pytest.mark.parametrize("playground", [True, False])
    def test_only_the_playground_caps_integrations(
        self, usage_type: UsageType, playground: bool
    ) -> None:
        with (
            patch.object(usage_limits, "IS_PLAYGROUND", playground),
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
        ):
            assert usage_limits.is_usage_type_limited(usage_type) is playground

    @pytest.mark.parametrize(
        ("usage_type", "count", "noun"),
        [
            (UsageType.MCP_SERVERS, "count_mcp_servers", "MCP servers"),
            (UsageType.CUSTOM_APIS, "count_custom_apis", "custom APIs"),
        ],
    )
    @pytest.mark.parametrize("refused", [False, True])
    def test_refuses_the_one_past_the_cap(
        self, usage_type: UsageType, count: str, noun: str, refused: bool
    ) -> None:
        """At the limit the next is refused; one below it, the next fits."""
        limit = PLAYGROUND.allowances[usage_type].limit
        with (
            patch.object(usage_limits, "IS_PLAYGROUND", True),
            patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
            patch.object(usage_limits, "tenant_limit_override_fn", return_value=None),
            patch.object(usage_limits, "mt_cloud_telemetry"),
            patch.object(usage_limits, "get_cache_backend"),
            patch.object(
                usage_limits.tenant_usage_db,
                count,
                return_value=limit if refused else limit - 1,
            ),
        ):
            call = partial(
                check_usage_and_raise, MagicMock(), usage_type, "t", pending_amount=1
            )
            if not refused:
                call()
                return
            with pytest.raises(OnyxError) as exc_info:
                call()
        assert exc_info.value.error_code == OnyxErrorCode.RATE_LIMITED
        assert exc_info.value.detail == (
            f"Your team has reached the playground's limit of {limit} {noun}. "
            "Your own Onyx has no such limit. Remove one, or talk to sales to "
            "raise it."
        )

    def test_locks_then_checks_one_more(self) -> None:
        events: list[str] = []
        db_session = MagicMock()
        with (
            patch.object(usage_limits, "IS_PLAYGROUND", True),
            patch.object(
                usage_limits.tenant_usage_db,
                "lock_tenant_integrations",
                side_effect=lambda *_: events.append("lock"),
            ) as lock,
            patch.object(
                usage_limits,
                "check_usage_and_raise",
                side_effect=lambda **_: events.append("check"),
            ) as check,
        ):
            usage_limits.check_integration_cap(db_session, "t", UsageType.MCP_SERVERS)
        assert events == ["lock", "check"]
        lock.assert_called_once_with(db_session, "t")
        check.assert_called_once_with(
            db_session=db_session,
            usage_type=UsageType.MCP_SERVERS,
            tenant_id="t",
            pending_amount=1,
        )

    def test_off_the_playground_nothing_is_locked_or_checked(self) -> None:
        with (
            patch.object(usage_limits, "IS_PLAYGROUND", False),
            patch.object(
                usage_limits.tenant_usage_db, "lock_tenant_integrations"
            ) as lock,
            patch.object(usage_limits, "check_usage_and_raise") as check,
        ):
            usage_limits.check_integration_cap(MagicMock(), "t", UsageType.CUSTOM_APIS)
        lock.assert_not_called()
        check.assert_not_called()
