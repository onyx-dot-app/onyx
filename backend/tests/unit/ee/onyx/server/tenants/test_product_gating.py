"""Tests for product gating functions."""

from unittest.mock import MagicMock, patch

import pytest


class TestIsTenantGated:
    """Tests for is_tenant_gated - the O(1) cache check used by middleware."""

    @pytest.mark.parametrize(
        "redis_result,expected",
        [
            (True, True),
            (False, False),
        ],
    )
    @patch("ee.onyx.server.tenants.product_gating.get_cache_backend")
    def test_tenant_gated_status(
        self,
        mock_get_redis: MagicMock,
        redis_result: bool,
        expected: bool,
    ) -> None:
        """is_tenant_gated reads the gated set from the replica."""
        from ee.onyx.server.tenants.product_gating import is_tenant_gated

        mock_redis = MagicMock()
        mock_redis.set_contains.return_value = redis_result
        mock_get_redis.return_value = mock_redis

        assert is_tenant_gated("test_tenant") is expected
        assert mock_get_redis.call_args.kwargs["replica"] is True

    @patch("ee.onyx.server.tenants.product_gating.get_cache_backend")
    def test_primary_read(self, mock_get_redis: MagicMock) -> None:
        """A destructive caller reads the gated set from the primary."""
        from ee.onyx.server.tenants.product_gating import is_tenant_gated

        mock_get_redis.return_value.set_contains.return_value = True

        assert is_tenant_gated("test_tenant", read_replica=False) is True
        assert mock_get_redis.call_args.kwargs["replica"] is False


class TestUpdateTenantGating:
    """update_tenant_gating keeps a tenant in at most one set: gated or
    read-only."""

    @pytest.mark.parametrize(
        "status,joins",
        [
            ("gated_access", "gated_tenants"),
            ("read_only", "read_only_tenants"),
            ("active", None),
        ],
    )
    @patch("ee.onyx.server.tenants.product_gating.get_cache_backend")
    def test_each_status_puts_the_tenant_in_one_set_or_none(
        self,
        mock_get_redis: MagicMock,
        status: str,
        joins: str | None,
    ) -> None:
        from ee.onyx.server.tenants.product_gating import update_tenant_gating
        from onyx.server.settings.models import ApplicationStatus

        mock_redis = MagicMock()
        mock_get_redis.return_value = mock_redis

        update_tenant_gating("test_tenant", ApplicationStatus(status))

        added = {call.args[0] for call in mock_redis.set_add.call_args_list}
        removed = {call.args[0] for call in mock_redis.set_remove.call_args_list}
        assert added == ({joins} if joins else set())
        assert removed == {"gated_tenants", "read_only_tenants"} - added


class TestPausedTenants:
    @patch("ee.onyx.server.tenants.product_gating.get_cache_backend")
    def test_paused_is_gated_and_read_only(self, mock_get_redis: MagicMock) -> None:
        from ee.onyx.server.tenants.product_gating import get_paused_tenants

        members = {"gated_tenants": [b"t_gated"], "read_only_tenants": [b"t_ro"]}
        mock_redis = MagicMock()
        mock_redis.set_members.side_effect = lambda key, limit: members[key]  # noqa: ARG005
        mock_get_redis.return_value = mock_redis

        assert get_paused_tenants() == {"t_gated", "t_ro"}


class TestIsTenantReadOnly:
    @pytest.mark.parametrize("member", [True, False])
    @patch("ee.onyx.server.tenants.product_gating.get_cache_backend")
    def test_read_only_reads_its_own_set_from_the_replica(
        self, mock_get_redis: MagicMock, member: bool
    ) -> None:
        from ee.onyx.server.tenants.product_gating import is_tenant_read_only

        mock_redis = MagicMock()
        mock_redis.set_contains.return_value = member
        mock_get_redis.return_value = mock_redis

        assert is_tenant_read_only("t_ro") is member
        mock_redis.set_contains.assert_called_once_with("read_only_tenants", "t_ro")
        assert mock_get_redis.call_args.kwargs["replica"] is True


def test_the_control_plane_can_send_read_only() -> None:
    from ee.onyx.server.tenants.models import ProductGatingRequest
    from onyx.server.settings.models import ApplicationStatus

    request = ProductGatingRequest.model_validate(
        {"tenant_id": "t_ro", "application_status": "read_only"}
    )

    assert request.application_status is ApplicationStatus.READ_ONLY


def test_the_sets_change_under_the_settings_lock() -> None:
    from collections.abc import Iterator
    from contextlib import contextmanager

    from ee.onyx.server.tenants import product_gating
    from onyx.server.settings.models import ApplicationStatus

    held: list[bool] = [False]
    seen: list[bool] = []

    @contextmanager
    def lock() -> Iterator[None]:
        held[0] = True
        yield
        held[0] = False

    with (
        patch.object(product_gating, "settings_write_lock", lock),
        patch.object(product_gating, "load_settings", return_value=MagicMock()),
        patch.object(product_gating, "store_settings"),
        patch.object(
            product_gating,
            "update_tenant_gating",
            side_effect=lambda *_a: seen.append(held[0]),
        ),
    ):
        product_gating.store_product_gating("t_ro", ApplicationStatus.READ_ONLY)

    assert seen == [True]
