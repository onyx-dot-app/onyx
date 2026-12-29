from unittest.mock import patch

from ee.onyx.server import tenant_usage_limits
from onyx.server.tenant_usage_limits import TenantUsageLimitOverrides
from onyx.server.usage_limits import NO_LIMIT
from onyx.utils.background_refresh import RemoteCopy

_Overrides = dict[str, TenantUsageLimitOverrides]


def test_no_copy_means_no_limits_and_old_copy_survives_a_failure() -> None:
    answers: list[_Overrides | None] = [
        None,
        {"t1": TenantUsageLimitOverrides(tenant_id="t1", llm_cost_cents_paid=5)},
        None,
    ]
    copy: RemoteCopy[_Overrides] = RemoteCopy(
        name="overrides", fetch=lambda: answers.pop(0), cache_duration=1000
    )
    read = tenant_usage_limits.get_tenant_usage_limit_overrides
    with (
        patch.object(tenant_usage_limits, "DEV_MODE", False),
        patch.object(tenant_usage_limits, "_usage_limit_overrides", copy),
    ):
        for _ in range(3):
            unlimited = read("t1")
            assert unlimited is not None
            assert unlimited.llm_cost_cents_paid == NO_LIMIT
        assert len(answers) == 2

        copy.refresh_now()
        for _ in range(2):
            limited = read("t1")
            assert limited is not None
            assert limited.llm_cost_cents_paid == 5
            assert read("t2") is None
            copy.refresh_now() if answers else None
