"""A failed schema drop must stop the tenant before the control plane delete.

Otherwise the schema stays live with no control plane row: no billing, no
trial gating and no decommission.
"""

from unittest.mock import MagicMock, patch

import pytest
from scripts.tenant_cleanup import no_bastion_cleanup_tenants as cleanup

TENANT_ID = "tenant_00000000-0000-0000-0000-000000000000"


@pytest.mark.parametrize("force", [True, False])
def test_failed_schema_drop_skips_control_plane_delete(force: bool) -> None:
    with (
        patch.object(cleanup, "get_tenant_status", return_value="GATED_ACCESS"),
        patch.object(cleanup, "get_tenant_users", return_value=[]),
        patch.object(cleanup, "check_documents_deleted"),
        patch.object(cleanup, "check_tenant_still_inactive"),
        patch.object(cleanup, "confirm_step", return_value=True),
        patch.object(
            cleanup,
            "drop_data_plane_schema",
            side_effect=RuntimeError("shard unreachable"),
        ),
        patch.object(cleanup, "cleanup_control_plane") as control_plane_delete,
        # The old interactive path asked to continue; answer yes to prove it no longer asks.
        patch("builtins.input", MagicMock(return_value="y")),
    ):
        cleaned = cleanup.cleanup_tenant(
            tenant_id=TENANT_ID,
            data_plane_pod="dp-pod",
            control_plane_pod="cp-pod",
            data_plane_context="dp",
            control_plane_context="cp",
            force=force,
        )

    assert cleaned is False
    control_plane_delete.assert_not_called()


def test_successful_schema_drop_deletes_control_plane_rows() -> None:
    with (
        patch.object(cleanup, "get_tenant_status", return_value="GATED_ACCESS"),
        patch.object(cleanup, "check_documents_deleted"),
        patch.object(cleanup, "check_tenant_still_inactive"),
        patch.object(cleanup, "drop_data_plane_schema"),
        patch.object(
            cleanup, "cleanup_control_plane", return_value=True
        ) as control_plane_delete,
    ):
        cleaned = cleanup.cleanup_tenant(
            tenant_id=TENANT_ID,
            data_plane_pod="dp-pod",
            control_plane_pod="cp-pod",
            data_plane_context="dp",
            control_plane_context="cp",
            force=True,
        )

    assert cleaned is True
    control_plane_delete.assert_called_once()
