"""The per-user exclusion set of the personal index.

A REVOKED re-check adds the document ID here. Retrieval leaves these IDs out
of the index query (a ``must_not`` on ``document_id``), so the next search
fills its results with other documents while the revoke task waits in the
queue. The revoke task removes the IDs of the documents that the pair still
holds when it finishes; the IDs of removed documents expire after
``EXCLUSION_TTL_S``. The set is a fast path, not the access control: the
retrieval re-check (F7) reads Postgres for every connector document, and a
document whose pair rows grant the user nothing there drops with no source
call. So an expired or lost entry exposes nothing."""

from collections.abc import Collection
from uuid import UUID

from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CACHE_TRANSIENT_ERRORS
from onyx.utils.logger import setup_logger

logger = setup_logger()

EXCLUSION_TTL_S = 600
EXCLUSION_CAP = 1000


def exclusion_key(user_id: UUID) -> str:
    return f"personal_index:excluded:{user_id}"


def add_excluded_documents(
    tenant_id: str, user_id: UUID, document_ids: Collection[str]
) -> bool:
    """Add or renew each ID for ``EXCLUSION_TTL_S``. Past ``EXCLUSION_CAP``,
    the oldest IDs go first; their chunks then drop at the re-check, as before.
    Cache errors are logged, not raised. Returns False when the write
    failed."""
    if not document_ids:
        return True
    cache = get_cache_backend(tenant_id=tenant_id)
    key = exclusion_key(user_id)
    try:
        for document_id in document_ids:
            cache.expiring_set_add(key, document_id, EXCLUSION_TTL_S, EXCLUSION_CAP)
    except CACHE_TRANSIENT_ERRORS:
        logger.exception(
            "Personal index: could not add %d documents to the exclusion set",
            len(document_ids),
        )
        return False
    return True


def get_excluded_documents(tenant_id: str, user_id: UUID) -> list[str]:
    """At most ``EXCLUSION_CAP`` IDs, newest first. On a cache error, returns
    no IDs: the re-check still drops the revoked chunks."""
    try:
        return get_cache_backend(tenant_id=tenant_id).expiring_set_members(
            exclusion_key(user_id), limit=EXCLUSION_CAP
        )
    except CACHE_TRANSIENT_ERRORS:
        logger.exception("Personal index: could not read the exclusion set")
        return []


def remove_excluded_documents(
    tenant_id: str, user_id: UUID, document_ids: Collection[str]
) -> None:
    """Cache errors are logged, not raised: the IDs expire on their own."""
    if not document_ids:
        return
    try:
        get_cache_backend(tenant_id=tenant_id).expiring_set_remove(
            exclusion_key(user_id), document_ids
        )
    except CACHE_TRANSIENT_ERRORS:
        logger.exception(
            "Personal index: could not remove %d documents from the exclusion set",
            len(document_ids),
        )
