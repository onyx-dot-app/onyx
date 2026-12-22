"""Tests for the Tier total ordering and tier_gate longest-prefix logic."""

import pytest

from ee.onyx.configs.license_enforcement_config import PATH_PREFIX_MIN_TIER
from ee.onyx.server.middleware.tier_gate import _required_tier
from onyx.server.gateway.configs import GATEWAY_PATH_PREFIX
from onyx.server.settings.models import Tier
from onyx.server.settings.tier_order import TIER_RANK, tier_at_least


class TestTierOrdering:
    def test_rank_is_strictly_increasing(self) -> None:
        assert TIER_RANK[Tier.COMMUNITY] < TIER_RANK[Tier.ENTERPRISE]

    @pytest.mark.parametrize("tier", list(Tier))
    def test_reflexive(self, tier: Tier) -> None:
        assert tier_at_least(tier, tier) is True

    @pytest.mark.parametrize(
        "current,required,expected",
        [
            (Tier.COMMUNITY, Tier.ENTERPRISE, False),
            (Tier.ENTERPRISE, Tier.COMMUNITY, True),
            (Tier.ENTERPRISE, Tier.ENTERPRISE, True),
        ],
    )
    def test_total_ordering(
        self, current: Tier, required: Tier, expected: bool
    ) -> None:
        assert tier_at_least(current, required) is expected


class TestTierGateLongestPrefix:
    def test_gateway_requires_enterprise_tier(self) -> None:
        assert PATH_PREFIX_MIN_TIER[GATEWAY_PATH_PREFIX] is Tier.ENTERPRISE
        assert _required_tier("/gateway/v1/models") is Tier.ENTERPRISE

    def test_enterprise_path_resolves(self) -> None:
        assert _required_tier("/admin/hooks/123") == Tier.ENTERPRISE

    def test_unmapped_path_returns_none(self) -> None:
        assert _required_tier("/manage/users") is None
        assert _required_tier("/chat") is None

    @pytest.mark.parametrize("prefix,expected", list(PATH_PREFIX_MIN_TIER.items()))
    def test_each_registered_prefix_resolves_to_its_tier(
        self, prefix: str, expected: Tier
    ) -> None:
        # Append a trailing segment so we exercise prefix matching, not
        # exact equality.
        assert _required_tier(f"{prefix}/anything") == expected
