"""Verify workspace credentials before tenant-specific middleware or public routes run."""

from concurrent.futures import ThreadPoolExecutor
from functools import cache, partial

from fastapi import Request

from ee.onyx.db.workspace_tokens import WorkspaceCredential, check_workspace
from ee.onyx.server.scim.auth import get_hashed_scim_token_from_request
from onyx.auth.api_key import get_hashed_api_key_from_request
from onyx.auth.pat import get_hashed_pat_from_request
from onyx.auth.utils import run_auth_lookup
from onyx.configs.app_configs import POSTGRES_API_SERVER_POOL_SIZE
from onyx.db.engine.shard_registry import get_catalog_shard_name, pool_budget_for_shard
from onyx.db.engine.shard_routing import (
    get_cached_shard_for_tenant,
    get_shard_for_tenant,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError

# Only one version poll can read Redis at a time. A second slot lets
# other callers read the local cache while that poll is in flight.
_ROUTE_CACHE_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="auth-route")


@cache
def _lookup_pool(shard: str, *, routing: bool = False) -> ThreadPoolExecutor:
    # Only configured shard names reach this cache. Reserve most connections
    # on each shard for authenticated work.
    size, _ = pool_budget_for_shard(shard, POSTGRES_API_SERVER_POOL_SIZE, 0)
    return ThreadPoolExecutor(
        max_workers=max(1, size // (8 if routing else 4)),
        thread_name_prefix="auth-catalog" if routing else f"auth-{shard}",
    )


async def _credential(request: Request) -> WorkspaceCredential:
    if pat := get_hashed_pat_from_request(request):
        return "pat", pat
    if key := await get_hashed_api_key_from_request(request):
        return "api_key", key
    if scim := get_hashed_scim_token_from_request(request):
        return "scim", scim
    raise OnyxError(OnyxErrorCode.UNAUTHENTICATED, "Invalid workspace credential.")


async def require_live_workspace(
    tenant_id: str, request: Request | None = None
) -> None:
    """A signed session needs only a schema check. Header hints need proof of possession."""
    credential = await _credential(request) if request is not None else None
    shard = await run_auth_lookup(
        _ROUTE_CACHE_POOL, partial(get_cached_shard_for_tenant, tenant_id)
    )
    if shard is None:
        # Recheck the cache after waiting. Another request may have filled it.
        shard = await run_auth_lookup(
            _lookup_pool(get_catalog_shard_name(), routing=True),
            partial(get_shard_for_tenant, tenant_id, statement_timeout_ms=2000),
        )
    if not await run_auth_lookup(
        _lookup_pool(shard), partial(check_workspace, shard, tenant_id, credential)
    ):
        raise OnyxError(OnyxErrorCode.UNAUTHENTICATED, "Invalid workspace credential.")
