"""Automatic deletion of a gated, idle Cloud tenant on the data plane.

The control plane selects tenants and calls `POST /tenants/decommission`. The
`decommission_tenant` Celery task does the deletion. The manual scripts in
`backend/scripts/tenant_cleanup` use the same functions.

A tenant with connectors is deleted too. The task deletes the tenant's chunks
from each shared search index before it drops the schema. The schema drop
removes the connector and document rows, so the per-document deletion path does
not run. A restored tenant must index its connectors again.

Known limit: chat retention can delete old messages, so a tenant that used the
product long ago can look never-used. This is accepted because a gated tenant
cannot make new activity.
"""

import time
from datetime import UTC, datetime, timedelta
from enum import Enum

import requests

from ee.onyx.configs.app_configs import TENANT_DECOMMISSION_IDLE_DAYS
from ee.onyx.db.tenant_decommission import (
    drop_tenant_schema_on_all_shards,
    get_tenant_activity,
    get_tenant_index_names,
)
from ee.onyx.db.user_tenant_mapping import remove_all_users_from_tenant
from ee.onyx.server.tenants.access import generate_data_plane_token
from ee.onyx.server.tenants.product_gating import is_tenant_gated
from onyx.background.celery.versioned_apps.client import app as client_app
from onyx.configs.app_configs import CONTROL_PLANE_API_BASE_URL
from onyx.configs.constants import OnyxCeleryQueues, OnyxCeleryTask
from onyx.db.engine.tenant_utils import tenant_schema_exists, validate_tenant_id
from onyx.db.tenant_shard import clear_tenant_placement
from onyx.document_index.interfaces import TenantState
from onyx.document_index.opensearch.index_reclaim import (
    ReclaimOutcome,
    reclaim_index_data,
)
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


def is_tenant_gated_on_primary(tenant_id: str) -> bool:
    """The gated check for destructive steps, read from the cache primary."""
    return is_tenant_gated(tenant_id, read_replica=False)


def check_decommission_eligibility(
    tenant_id: str,
    idle_days: int = TENANT_DECOMMISSION_IDLE_DAYS,
) -> DecommissionRefusalReason | None:
    """None when the tenant can be deleted, else the reason it cannot.

    Eligible: the schema exists, the tenant is in the gated set, and it has no
    chat message or Craft session, or the latest is older than `idle_days`.
    Connectors do not block deletion.
    """
    if not validate_tenant_id(tenant_id) or not tenant_schema_exists(tenant_id):
        return DecommissionRefusalReason.UNKNOWN_TENANT

    if not is_tenant_gated_on_primary(tenant_id):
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
    index_attempts: int = 0,
) -> None:
    client_app.send_task(
        OnyxCeleryTask.CLOUD_DECOMMISSION_TENANT,
        kwargs={
            "tenant_id": tenant_id,
            "first_attempt_at": first_attempt_at,
            "index_attempts": index_attempts,
        },
        queue=OnyxCeleryQueues.MONITORING,
        countdown=countdown_s,
        expires=countdown_s + _DECOMMISSION_TASK_EXPIRES_S,
    )


def delete_tenant_index_data(tenant_id: str, time_budget_s: float) -> ReclaimOutcome:
    """Delete the tenant's chunks from every search index its schema names.

    Each `reclaim_index_data` call deletes one bounded batch. Batches continue
    until all indexes are empty or `time_budget_s` is used. INCOMPLETE means that
    chunks remain and the caller must run this again. Safe to run again.
    """
    # Always multitenant: a single-tenant reclaim drops the whole shared index.
    tenant_state = TenantState(tenant_id=tenant_id, multitenant=True)
    deadline = time.monotonic() + time_budget_s
    for index_name in get_tenant_index_names(tenant_id):
        while reclaim_index_data(index_name, tenant_state) != ReclaimOutcome.COMPLETE:
            if time.monotonic() >= deadline:
                return ReclaimOutcome.INCOMPLETE
    return ReclaimOutcome.COMPLETE


def delete_tenant_catalog_records(tenant_id: str) -> None:
    """Delete the tenant's user mappings and shard placement. Safe to run again."""
    remove_all_users_from_tenant(tenant_id)
    clear_tenant_placement(tenant_id)


def delete_tenant_data_plane_records(tenant_id: str) -> list[str]:
    """Drop the tenant's schema on every shard, then its catalog records. Safe
    to run again. Returns the shards that had the schema."""
    dropped_from = drop_tenant_schema_on_all_shards(tenant_id)
    # Runs when no schema was found too, so a retry after a partial run finishes.
    delete_tenant_catalog_records(tenant_id)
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
