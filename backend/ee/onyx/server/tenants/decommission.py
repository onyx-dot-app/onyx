"""Automatic deletion of a gated, idle Cloud tenant on the data plane.

The control plane selects tenants and calls `POST /tenants/decommission`. The
`decommission_tenant` Celery task does the deletion. The manual scripts in
`backend/scripts/tenant_cleanup` use the same functions.

Search index chunks are not deleted here. Cloud keeps them for a restore.
"""

from datetime import UTC, datetime, timedelta
from enum import Enum

import requests

from ee.onyx.configs.app_configs import TENANT_DECOMMISSION_IDLE_DAYS
from ee.onyx.db.tenant_decommission import (
    drop_tenant_schema_on_all_shards,
    get_tenant_activity,
)
from ee.onyx.db.user_tenant_mapping import remove_all_users_from_tenant
from ee.onyx.server.tenants.access import generate_data_plane_token
from ee.onyx.server.tenants.product_gating import is_tenant_gated
from onyx.background.celery.tasks.beat_schedule import BEAT_EXPIRES_DEFAULT
from onyx.background.celery.versioned_apps.client import app as client_app
from onyx.configs.app_configs import CONTROL_PLANE_API_BASE_URL
from onyx.configs.constants import (
    OnyxCeleryPriority,
    OnyxCeleryQueues,
    OnyxCeleryTask,
)
from onyx.db.connector_credential_pair import (
    get_connector_credential_pairs,
    update_connector_credential_pair_from_id,
)
from onyx.db.engine.sql_engine import get_session_with_tenant
from onyx.db.engine.tenant_utils import tenant_schema_exists, validate_tenant_id
from onyx.db.enums import ConnectorCredentialPairStatus
from onyx.db.index_attempt import cancel_indexing_attempts_for_ccpair
from onyx.db.tenant_shard import clear_tenant_placement
from onyx.utils.logger import setup_logger

logger = setup_logger()

_CONTROL_PLANE_TIMEOUT_S = 30
# A queued run that has not started by then is dropped. The control plane asks
# again on its next pass.
_DECOMMISSION_TASK_EXPIRES_S = 60 * 60


class DecommissionRefusalReason(str, Enum):
    RECENT_ACTIVITY = "recent_activity"
    NOT_GATED = "not_gated"
    UNKNOWN_TENANT = "unknown_tenant"


def check_decommission_eligibility(
    tenant_id: str,
    idle_days: int = TENANT_DECOMMISSION_IDLE_DAYS,
) -> DecommissionRefusalReason | None:
    """None when the tenant can be deleted, else the reason it cannot.

    Eligible: the schema exists, the tenant is in the gated set, and it has no
    chat message or Craft session, or the latest is older than `idle_days`.
    """
    if not validate_tenant_id(tenant_id) or not tenant_schema_exists(tenant_id):
        return DecommissionRefusalReason.UNKNOWN_TENANT

    if not is_tenant_gated(tenant_id):
        return DecommissionRefusalReason.NOT_GATED

    activity = get_tenant_activity(tenant_id)
    if activity is None:
        return DecommissionRefusalReason.UNKNOWN_TENANT

    last_activity_at = activity.last_activity_at
    if last_activity_at is not None and last_activity_at > datetime.now(
        UTC
    ) - timedelta(days=idle_days):
        return DecommissionRefusalReason.RECENT_ACTIVITY

    return None


def send_decommission_tenant_task(
    tenant_id: str,
    first_attempt_at: float | None = None,
    countdown_s: int = 0,
) -> None:
    client_app.send_task(
        OnyxCeleryTask.CLOUD_DECOMMISSION_TENANT,
        kwargs={"tenant_id": tenant_id, "first_attempt_at": first_attempt_at},
        queue=OnyxCeleryQueues.MONITORING,
        countdown=countdown_s,
        expires=countdown_s + _DECOMMISSION_TASK_EXPIRES_S,
    )


def mark_all_cc_pairs_for_deletion(tenant_id: str) -> int:
    """Cancel pending index attempts, set every cc_pair to DELETING and start
    the connector deletion check. Returns the cc_pair count."""
    with get_session_with_tenant(tenant_id=tenant_id) as db_session:
        cc_pairs = get_connector_credential_pairs(db_session=db_session)
        for cc_pair in cc_pairs:
            cancel_indexing_attempts_for_ccpair(
                cc_pair_id=cc_pair.id,
                db_session=db_session,
                include_secondary_index=True,
            )
            if cc_pair.status != ConnectorCredentialPairStatus.DELETING:
                update_connector_credential_pair_from_id(
                    db_session=db_session,
                    cc_pair_id=cc_pair.id,
                    status=ConnectorCredentialPairStatus.DELETING,
                )
        db_session.commit()

    client_app.send_task(
        OnyxCeleryTask.CHECK_FOR_CONNECTOR_DELETION,
        kwargs={"tenant_id": tenant_id},
        priority=OnyxCeleryPriority.HIGH,
        expires=BEAT_EXPIRES_DEFAULT,
    )
    return len(cc_pairs)


def delete_tenant_data_plane_records(tenant_id: str) -> list[str]:
    """Drop the tenant's schema on every shard, then its user mappings and shard
    placement. Safe to run again. Returns the shards that had the schema."""
    dropped_from = drop_tenant_schema_on_all_shards(tenant_id)
    # Runs when no schema was found too, so a retry after a partial run finishes.
    remove_all_users_from_tenant(tenant_id)
    clear_tenant_placement(tenant_id)
    return dropped_from


def delete_tenant_from_control_plane(tenant_id: str) -> None:
    """Delete the tenant's control plane rows. The control plane returns 200
    when the tenant does not exist, so a retry succeeds."""
    headers = {
        "Authorization": f"Bearer {generate_data_plane_token()}",
        "Content-Type": "application/json",
    }
    response = requests.delete(
        f"{CONTROL_PLANE_API_BASE_URL}/tenants/delete",
        headers=headers,
        json={"tenant_id": tenant_id},
        timeout=_CONTROL_PLANE_TIMEOUT_S,
    )
    if response.status_code != 200:
        raise RuntimeError(
            f"Control plane tenant deletion failed for {tenant_id}: "
            f"{response.status_code} {response.text}"
        )
