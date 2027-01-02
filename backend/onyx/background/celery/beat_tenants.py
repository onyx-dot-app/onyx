"""Which tenants beat leaves out, for code that sends a beat task itself."""

from onyx.background.celery.tasks.beat_schedule import beat_task_templates
from onyx.utils.variable_functionality import fetch_ee_implementation_or_noop
from shared_configs.configs import IGNORED_SYNCING_TENANT_LIST, MULTI_TENANT

# The beat entries mark the tasks that also run for a gated or read-only tenant.
_TASKS_FOR_GATED_TENANTS = frozenset(
    template["task"]
    for template in beat_task_templates
    if not template["options"].get("skip_gated", True)
)


def beat_skips_tenant(task_name: str, tenant_id: str) -> bool:
    """Whether beat does not send this task for the tenant: the operator excluded the
    tenant, its data is being deleted, or it is gated or read-only. Work gating is left
    out, because the caller knows that there is work."""
    if IGNORED_SYNCING_TENANT_LIST and tenant_id in IGNORED_SYNCING_TENANT_LIST:
        return True
    if not MULTI_TENANT:
        return False
    get_deleting_tenants = fetch_ee_implementation_or_noop(
        "onyx.server.tenants.deleting_tenants", "get_deleting_tenants", set()
    )
    if tenant_id in get_deleting_tenants():
        return True
    return task_name not in _TASKS_FOR_GATED_TENANTS and any(
        fetch_ee_implementation_or_noop(
            "onyx.server.tenants.product_gating", rule, False
        )(tenant_id)
        for rule in ("is_tenant_gated", "is_tenant_read_only")
    )
