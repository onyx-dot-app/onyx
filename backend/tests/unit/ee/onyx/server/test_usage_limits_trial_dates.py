from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from ee.onyx.server import usage_limits
from ee.onyx.server.tenants.models import TenantUsageLimitState
from onyx.server.models import TrialDates

ENDS = datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc)
DELETED = ENDS + timedelta(days=7)


def test_reads_both_dates_from_the_shared_entry_each_time() -> None:
    state = TenantUsageLimitState(trial_end=ENDS, delete_at=DELETED)
    with (
        patch.object(usage_limits, "MULTI_TENANT", True),
        patch.object(
            usage_limits, "cached_tenant_usage_limit_state", return_value=state
        ) as read,
    ):
        assert usage_limits.tenant_trial_dates("tenant_abc") == TrialDates(
            end=ENDS, delete_at=DELETED
        )
        usage_limits.tenant_trial_dates("tenant_abc")
    # A sales extension moves both dates, so neither is kept in memory.
    assert read.call_count == 2


def test_single_tenant_has_no_trial() -> None:
    with (
        patch.object(usage_limits, "MULTI_TENANT", False),
        patch.object(usage_limits, "cached_tenant_usage_limit_state") as read,
    ):
        assert usage_limits.tenant_trial_dates("tenant_abc") == TrialDates()
    read.assert_not_called()


def test_a_failed_read_is_unknown() -> None:
    with (
        patch.object(usage_limits, "MULTI_TENANT", True),
        patch.object(
            usage_limits,
            "cached_tenant_usage_limit_state",
            side_effect=RuntimeError("down"),
        ),
    ):
        assert usage_limits.tenant_trial_dates("tenant_abc") == TrialDates()
