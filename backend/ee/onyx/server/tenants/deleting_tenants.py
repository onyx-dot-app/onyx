"""Tenants whose data is being deleted. The cloud beat fan-out skips them, so
no new scheduled task starts on a tenant while its stores are emptied. A task
already sent keeps running until it ends or expires."""

from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CacheBackend
from onyx.configs.constants import ONYX_CLOUD_TENANT_ID
from onyx.utils.logger import setup_logger

logger = setup_logger()

DELETING_TENANTS_KEY = "deleting_tenants"
# Each tenant also has its own expiring key. A member whose key is gone is not
# read as deleting, so a delete that stops for good frees its tenant.
_DELETING_TENANT_KEY_PREFIX = "tenant_delete:deleting:"
DELETING_TENANT_TTL_S = 24 * 60 * 60
# Bound for one read of the set. The cache API needs an explicit limit.
_MAX_DELETING_TENANTS = 100_000


def _tenant_key(tenant_id: str) -> str:
    return f"{_DELETING_TENANT_KEY_PREFIX}{tenant_id}"


def mark_tenant_deleting(tenant_id: str) -> None:
    """Mark the tenant, and drop the members whose own key expired."""
    cache = get_cache_backend(tenant_id=ONYX_CLOUD_TENANT_ID)
    # The key first: a member is read as deleting only while its key lives.
    cache.set(_tenant_key(tenant_id), 1, ex=DELETING_TENANT_TTL_S)
    cache.set_add(DELETING_TENANTS_KEY, tenant_id)
    _drop_expired_members(cache)


def _drop_expired_members(cache: CacheBackend) -> None:
    members = [
        member.decode()
        for member in cache.set_members(
            DELETING_TENANTS_KEY, limit=_MAX_DELETING_TENANTS
        )
    ]
    live_keys = cache.exists_many([_tenant_key(member) for member in members])
    for member in members:
        if _tenant_key(member) in live_keys:
            continue
        cache.set_remove(DELETING_TENANTS_KEY, member)
        # A mark that renewed the key meanwhile keeps its member.
        if cache.exists(_tenant_key(member)):
            cache.set_add(DELETING_TENANTS_KEY, member)


def unmark_tenant_deleting(tenant_id: str) -> None:
    cache = get_cache_backend(tenant_id=ONYX_CLOUD_TENANT_ID)
    cache.set_remove(DELETING_TENANTS_KEY, tenant_id)
    cache.delete(_tenant_key(tenant_id))


def get_deleting_tenants() -> set[str]:
    cache = get_cache_backend(tenant_id=ONYX_CLOUD_TENANT_ID, replica=True)
    members = cache.set_members(DELETING_TENANTS_KEY, limit=_MAX_DELETING_TENANTS)
    if len(members) == _MAX_DELETING_TENANTS:
        logger.error(
            "The deleting tenant set reached the read limit of %s; some deleting "
            "tenants are missing from this read",
            _MAX_DELETING_TENANTS,
        )
    tenant_ids = {member.decode() for member in members}
    live_keys = cache.exists_many([_tenant_key(tenant_id) for tenant_id in tenant_ids])
    return {
        tenant_id for tenant_id in tenant_ids if _tenant_key(tenant_id) in live_keys
    }
