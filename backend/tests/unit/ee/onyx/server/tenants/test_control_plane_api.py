"""Tests for the routes the control plane calls on the data plane."""

from collections.abc import Generator
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from ee.onyx.server.license.models import CustomerTier
from ee.onyx.server.tenants.control_plane_api import (
    TENANT_DELETE_TASK_EXPIRES_S,
    push_usage_limit_overrides,
    report_and_queue_tenant_delete,
    update_tier,
)
from ee.onyx.server.tenants.models import (
    TenantDataCounts,
    TenantDataDeleteRequest,
    TierUpdateRequest,
    UsageLimitOverridesPushRequest,
)
from ee.onyx.server.tenants.tenant_delete import TENANT_DELETE_QUEUED_TTL_S
from onyx.configs.constants import OnyxCeleryQueues
from onyx.db.usage import UsageType
from onyx.error_handling.exceptions import OnyxError


class TestUpdateTier:
    """Tests for the /tenants/tier-update receiver (control-plane -> data-plane)."""

    def _request(self) -> TierUpdateRequest:
        return TierUpdateRequest(
            tenant_id="tenant_abc",
            customer_tier=CustomerTier.BUSINESS,
            trial_end=None,
        )

    def test_invalidates_billing_cache_on_success(self) -> None:
        """A control-plane tier push must drop the cached billing/trial lookup so
        an upgrade takes effect without waiting on the TTL backstop."""
        with (
            patch(
                "ee.onyx.server.tenants.control_plane_api.update_tenant_tier"
            ) as mock_update,
            patch(
                "ee.onyx.server.tenants.control_plane_api.invalidate_billing_cache",
                return_value=True,
            ) as mock_invalidate,
        ):
            result = update_tier(self._request(), None)

        assert result.updated is True
        mock_update.assert_called_once()
        mock_invalidate.assert_called_once_with("tenant_abc")

    def test_skips_invalidation_when_tier_update_fails(self) -> None:
        """If the tier write fails the endpoint reports failure and must not
        invalidate the billing cache (nothing changed)."""
        with (
            patch(
                "ee.onyx.server.tenants.control_plane_api.update_tenant_tier",
                side_effect=RuntimeError("boom"),
            ),
            patch(
                "ee.onyx.server.tenants.control_plane_api.invalidate_billing_cache"
            ) as mock_invalidate,
        ):
            result = update_tier(self._request(), None)

        assert result.updated is False
        mock_invalidate.assert_not_called()

    def test_reports_failure_when_invalidation_fails(self) -> None:
        """A failed billing-cache drop must report updated=False so the control
        plane does not treat a still-stale cache as refreshed."""
        with (
            patch("ee.onyx.server.tenants.control_plane_api.update_tenant_tier"),
            patch(
                "ee.onyx.server.tenants.control_plane_api.invalidate_billing_cache",
                return_value=False,
            ) as mock_invalidate,
        ):
            result = update_tier(self._request(), None)

        assert result.updated is False
        mock_invalidate.assert_called_once()


class TestPushUsageLimitOverrides:
    """Tests for the /tenants/usage-limit-overrides receiver."""

    def _request(self) -> UsageLimitOverridesPushRequest:
        return UsageLimitOverridesPushRequest(
            tenant_id="tenant_abc",
            trial_start=datetime(2026, 11, 25, 14, 7, tzinfo=timezone.utc),
            trial_end=datetime(2026, 12, 9, 14, 7, tzinfo=timezone.utc),
            limits={"llm_cost_cents": 10000},
        )

    def test_stores_the_state_on_the_playground(self) -> None:
        with (
            patch("ee.onyx.server.tenants.control_plane_api.IS_PLAYGROUND", True),
            patch(
                "ee.onyx.server.tenants.control_plane_api.store_tenant_usage_limit_state",
                return_value=True,
            ) as store,
        ):
            result = push_usage_limit_overrides(self._request(), None)

        assert result.updated is True
        tenant_id, state = store.call_args.args
        assert tenant_id == "tenant_abc"
        assert state.trial_start == datetime(2026, 11, 25, 14, 7, tzinfo=timezone.utc)
        assert state.trial_end == datetime(2026, 12, 9, 14, 7, tzinfo=timezone.utc)
        assert state.limits == {UsageType.LLM_COST: 10000}

    def test_refused_off_the_playground(self) -> None:
        with (
            patch("ee.onyx.server.tenants.control_plane_api.IS_PLAYGROUND", False),
            patch(
                "ee.onyx.server.tenants.control_plane_api.store_tenant_usage_limit_state"
            ) as store,
        ):
            result = push_usage_limit_overrides(self._request(), None)

        assert result.updated is False
        store.assert_not_called()

    def test_reports_a_failed_write_so_the_control_plane_retries(self) -> None:
        with (
            patch("ee.onyx.server.tenants.control_plane_api.IS_PLAYGROUND", True),
            patch(
                "ee.onyx.server.tenants.control_plane_api.store_tenant_usage_limit_state",
                return_value=False,
            ),
        ):
            result = push_usage_limit_overrides(self._request(), None)

        assert result.updated is False


class TestDeleteTenantData:
    """Tests for the /tenants/data-delete receiver."""

    _TENANT_ID = "tenant_0b1c2d3e-4f50-6172-8394-a5b6c7d8e9f0"
    _EMPTY = TenantDataCounts(
        opensearch_chunks=0,
        s3_objects=0,
        redis_keys=0,
        schema_shards=[],
        catalog_rows=0,
    )

    @pytest.fixture(autouse=True)
    def allowed(self) -> Generator[MagicMock, None, None]:
        with patch(
            "ee.onyx.server.tenants.control_plane_api.check_delete_allowed",
            return_value=None,
        ) as mock_allowed:
            yield mock_allowed

    def test_refused_delete_queues_nothing(self, allowed: MagicMock) -> None:
        allowed.return_value = "tenant is not gated"
        with (
            patch(
                "ee.onyx.server.tenants.control_plane_api.count_tenant_data",
                return_value=self._EMPTY.model_copy(update={"s3_objects": 2}),
            ),
            patch(
                "ee.onyx.server.tenants.control_plane_api.try_mark_delete_queued"
            ) as mock_mark,
            patch(
                "ee.onyx.server.tenants.control_plane_api.unmark_tenant_deleting"
            ) as mock_unmark,
            patch("ee.onyx.server.tenants.control_plane_api.client_app") as mock_app,
        ):
            report = report_and_queue_tenant_delete(
                TenantDataDeleteRequest(tenant_id=self._TENANT_ID), None
            )

        assert report.status == "refused"
        assert report.reason == "tenant is not gated"
        mock_mark.assert_not_called()
        mock_app.send_task.assert_not_called()
        mock_unmark.assert_called_once_with(self._TENANT_ID)

    @pytest.mark.parametrize(
        ("left", "status"),
        [
            ({}, "deleted"),
            ({"opensearch_chunks": 1}, "in_progress"),
            ({"s3_objects": 1}, "in_progress"),
            ({"redis_keys": 1}, "in_progress"),
            ({"schema_shards": ["default"]}, "in_progress"),
            ({"catalog_rows": 1}, "in_progress"),
        ],
    )
    def test_status_follows_what_is_left(
        self, left: dict[str, object], status: str
    ) -> None:
        counts = self._EMPTY.model_copy(update=left)
        with (
            patch(
                "ee.onyx.server.tenants.control_plane_api.count_tenant_data",
                return_value=counts,
            ),
            patch(
                "ee.onyx.server.tenants.control_plane_api.try_mark_delete_queued",
                return_value=True,
            ),
            patch("ee.onyx.server.tenants.control_plane_api.client_app") as mock_app,
        ):
            report = report_and_queue_tenant_delete(
                TenantDataDeleteRequest(tenant_id=self._TENANT_ID), None
            )

        assert report.status == status
        assert report.tenant_id == self._TENANT_ID
        assert report.counts == counts
        # A delete is queued exactly when something is left.
        assert mock_app.send_task.called is (status == "in_progress")

    def test_queues_one_delete_with_an_expiry(self) -> None:
        with (
            patch(
                "ee.onyx.server.tenants.control_plane_api.count_tenant_data",
                return_value=self._EMPTY.model_copy(update={"redis_keys": 1}),
            ),
            patch(
                "ee.onyx.server.tenants.control_plane_api.try_mark_delete_queued",
                side_effect=[True, False],
            ),
            patch("ee.onyx.server.tenants.control_plane_api.client_app") as mock_app,
        ):
            for _ in range(2):
                report_and_queue_tenant_delete(
                    TenantDataDeleteRequest(tenant_id=self._TENANT_ID), None
                )

        mock_app.send_task.assert_called_once()
        kwargs = mock_app.send_task.call_args.kwargs
        assert kwargs["kwargs"] == {"tenant_id": self._TENANT_ID}
        assert kwargs["queue"] == OnyxCeleryQueues.TENANT_DELETE
        # A task no worker took expires before its marker, so the next hourly
        # call can queue again.
        assert kwargs["expires"] == TENANT_DELETE_TASK_EXPIRES_S
        assert TENANT_DELETE_TASK_EXPIRES_S < TENANT_DELETE_QUEUED_TTL_S

    def test_frees_the_queue_when_sending_fails(self) -> None:
        with (
            patch(
                "ee.onyx.server.tenants.control_plane_api.count_tenant_data",
                return_value=self._EMPTY.model_copy(update={"redis_keys": 1}),
            ),
            patch(
                "ee.onyx.server.tenants.control_plane_api.try_mark_delete_queued",
                return_value=True,
            ),
            patch(
                "ee.onyx.server.tenants.control_plane_api.clear_delete_queued"
            ) as mock_clear,
            patch("ee.onyx.server.tenants.control_plane_api.client_app") as mock_app,
        ):
            mock_app.send_task.side_effect = ConnectionError("broker down")
            with pytest.raises(ConnectionError):
                report_and_queue_tenant_delete(
                    TenantDataDeleteRequest(tenant_id=self._TENANT_ID), None
                )

        mock_clear.assert_called_once_with(self._TENANT_ID)

    @pytest.mark.parametrize(
        "tenant_id",
        ["public", "tenant_abc", "", "pg_catalog", "tenant_template", "tenant_dev"],
    )
    def test_rejects_an_id_that_is_not_a_tenant_id(self, tenant_id: str) -> None:
        with patch(
            "ee.onyx.server.tenants.control_plane_api.count_tenant_data"
        ) as mock_count:
            with pytest.raises(OnyxError):
                report_and_queue_tenant_delete(
                    TenantDataDeleteRequest(tenant_id=tenant_id), None
                )

        mock_count.assert_not_called()
