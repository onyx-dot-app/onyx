from datetime import datetime, timezone
from unittest.mock import patch

from ee.onyx.server import usage_limits

ENDS = datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc)


def test_reads_the_cached_trial_end() -> None:
    with (
        patch.object(usage_limits, "MULTI_TENANT", True),
        patch.object(usage_limits, "cached_tenant_trial_end", return_value=ENDS),
    ):
        assert usage_limits.tenant_trial_end("tenant_abc") == ENDS


def test_single_tenant_has_no_trial_end() -> None:
    with (
        patch.object(usage_limits, "MULTI_TENANT", False),
        patch.object(usage_limits, "cached_tenant_trial_end") as read,
    ):
        assert usage_limits.tenant_trial_end("tenant_abc") is None
    read.assert_not_called()


def test_a_failed_read_is_unknown() -> None:
    with (
        patch.object(usage_limits, "MULTI_TENANT", True),
        patch.object(
            usage_limits, "cached_tenant_trial_end", side_effect=RuntimeError("down")
        ),
    ):
        assert usage_limits.tenant_trial_end("tenant_abc") is None
