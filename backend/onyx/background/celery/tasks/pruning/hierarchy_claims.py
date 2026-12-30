"""Hierarchy node pruning after a complete listing, shared by the prune and by
a listing-only user pair run (personal index)."""

from sqlalchemy.orm import Session

from onyx.configs.constants import DocumentSource
from onyx.db.hierarchy import (
    cleanup_unowned_hierarchy_nodes,
    remove_stale_hierarchy_node_cc_pair_entries,
)
from onyx.redis.redis_hierarchy import (
    HierarchyNodeCacheEntry,
    cache_hierarchy_nodes_batch,
    evict_hierarchy_nodes_from_cache,
)
from onyx.redis.tenant_redis_client import TenantRedisClient
from onyx.utils.logger import setup_logger

logger = setup_logger()


def prune_hierarchy_claims(
    db_session: Session,
    redis_client: TenantRedisClient,
    *,
    source: DocumentSource,
    cc_pair_id: int,
    connector_id: int,
    credential_id: int,
    live_node_ids: set[int],
) -> None:
    """Removes the pair's claim on each node not in ``live_node_ids``, then
    deletes the nodes that no pair claims and updates the node cache."""
    stale_removed = remove_stale_hierarchy_node_cc_pair_entries(
        db_session=db_session,
        connector_id=connector_id,
        credential_id=credential_id,
        live_hierarchy_node_ids=live_node_ids,
        commit=True,
    )
    deleted_raw_ids, reparented_nodes = cleanup_unowned_hierarchy_nodes(
        db_session=db_session,
        source=source,
        commit=True,
    )
    if deleted_raw_ids:
        evict_hierarchy_nodes_from_cache(redis_client, source, deleted_raw_ids)
    if reparented_nodes:
        cache_hierarchy_nodes_batch(
            redis_client,
            source,
            [HierarchyNodeCacheEntry.from_db_model(node) for node in reparented_nodes],
        )
    if stale_removed or deleted_raw_ids or reparented_nodes:
        logger.info(
            "Hierarchy node pruning: cc_pair=%s stale_entries_removed=%s "
            "nodes_deleted=%s nodes_reparented=%s",
            cc_pair_id,
            stale_removed,
            len(deleted_raw_ids),
            len(reparented_nodes),
        )
