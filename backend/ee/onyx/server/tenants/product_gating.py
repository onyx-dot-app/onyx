from ee.onyx.configs.app_configs import GATED_TENANTS_KEY, READ_ONLY_TENANTS_KEY
from onyx.cache.factory import get_cache_backend
from onyx.configs.constants import ONYX_CLOUD_TENANT_ID
from onyx.server.settings.models import ApplicationStatus
from onyx.server.settings.store import (
    load_settings,
    settings_write_lock,
    store_settings,
)
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR

logger = setup_logger()

# Bound for one read of a tenant set. The cache API needs an explicit limit.
_MAX_TENANT_SET_READ = 1_000_000

# The tenant set each status puts a tenant in. A tenant is in at most one.
_STATUS_SETS = {
    ApplicationStatus.GATED_ACCESS: GATED_TENANTS_KEY,
    ApplicationStatus.READ_ONLY: READ_ONLY_TENANTS_KEY,
}


def update_tenant_gating(tenant_id: str, status: ApplicationStatus) -> None:
    cache = get_cache_backend(tenant_id=ONYX_CLOUD_TENANT_ID)
    for set_status, key in _STATUS_SETS.items():
        if status == set_status:
            cache.set_add(key, tenant_id)
        else:
            cache.set_remove(key, tenant_id)


def store_product_gating(tenant_id: str, application_status: ApplicationStatus) -> None:
    token = CURRENT_TENANT_ID_CONTEXTVAR.set(tenant_id)
    try:
        # Shares the settings write lock so a concurrent settings writer cannot
        # merge onto a stale snapshot and drop application_status.
        # The tenant sets change under the same lock, so overlapping updates
        # leave the sets matching the last stored status.
        with settings_write_lock():
            settings = load_settings(raise_on_error=True)
            settings.application_status = application_status
            store_settings(settings)
            update_tenant_gating(tenant_id, application_status)
    finally:
        CURRENT_TENANT_ID_CONTEXTVAR.reset(token)


def overwrite_full_gated_set(tenant_ids: list[str]) -> None:
    get_cache_backend(tenant_id=ONYX_CLOUD_TENANT_ID).set_replace(
        GATED_TENANTS_KEY, tenant_ids
    )


def _tenant_set(key: str) -> set[str]:
    cache = get_cache_backend(tenant_id=ONYX_CLOUD_TENANT_ID, replica=True)
    members = cache.set_members(key, limit=_MAX_TENANT_SET_READ)
    if len(members) == _MAX_TENANT_SET_READ:
        logger.error(
            "The tenant set %s reached the read limit of %s; some tenants are "
            "missing from this read",
            key,
            _MAX_TENANT_SET_READ,
        )
    return {tenant_id.decode("utf-8") for tenant_id in members}


def get_gated_tenants() -> set[str]:
    return _tenant_set(GATED_TENANTS_KEY)


def get_read_only_tenants() -> set[str]:
    return _tenant_set(READ_ONLY_TENANTS_KEY)


def get_paused_tenants() -> set[str]:
    """Tenants nothing may run for in the background: gated or read-only."""
    return get_gated_tenants() | get_read_only_tenants()


def is_tenant_gated(tenant_id: str, read_replica: bool = True) -> bool:
    """Fast O(1) check if tenant is in gated set (multi-tenant only).

    Pass `read_replica=False` before a destructive step: the replica can lag
    behind a recent ungating."""
    cache = get_cache_backend(tenant_id=ONYX_CLOUD_TENANT_ID, replica=read_replica)
    return cache.set_contains(GATED_TENANTS_KEY, tenant_id)


def is_tenant_read_only(tenant_id: str) -> bool:
    """Whether a playground tenant is in the read-only week after its trial."""
    cache = get_cache_backend(tenant_id=ONYX_CLOUD_TENANT_ID, replica=True)
    return cache.set_contains(READ_ONLY_TENANTS_KEY, tenant_id)
