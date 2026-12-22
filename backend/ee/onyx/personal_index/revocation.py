"""The REVOKED path of the personal index.

The retrieval re-check (and the hierarchy re-check) call ``handle_revoked`` and
``handle_revoked_hierarchy_nodes`` on the request path when the source says
REVOKED. These functions never write Postgres or the document index. They add
the documents to the user's exclusion set and send one revoke task per user
pair. The task checks again with the source and only then removes the pair's
rows through the batch cleanup that pruning also uses. A SYNC_CHECK target
(a synced grant checked at search time) gets one task per connector instead,
which removes the user's email from the document's ACL.

One task per (pair, document): a pending key, set with SET NX, lives as long
as the task message (``PENDING_TTL_S``). A document whose key is set gets no
new task. The task deletes the key when it finishes. A duplicate task that gets
through is safe: the cleanup locks the document rows and skips a document that
the pair no longer holds."""

from collections import defaultdict
from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from ee.onyx.personal_index.check_target import CheckKind, CheckTarget
from ee.onyx.personal_index.exclusion import (
    add_excluded_documents,
    remove_excluded_documents,
)
from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CACHE_TRANSIENT_ERRORS, CacheBackend
from onyx.configs.constants import (
    CELERY_DOCUMENT_CLEANUP_TASK_EXPIRES,
    OnyxCeleryPriority,
    OnyxCeleryQueues,
    OnyxCeleryTask,
)
from onyx.connectors.personal_index.models import AccessResult
from onyx.db.connector_credential_pair import get_connector_credential_pair
from onyx.db.enums import CCPairRole
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

# A pending key lives exactly as long as its task message: when the key
# expires, the message has expired too, so a new task is correct.
PENDING_TTL_S = CELERY_DOCUMENT_CLEANUP_TASK_EXPIRES

# The cached REVOKED answer of the retrieval re-check (see recheck_document_cache_key).
RECHECK_REVOKED = AccessResult.REVOKED.value.encode()


def revoke_pending_key(cc_pair_id: int, document_id: str) -> str:
    return f"personal_index:revoke_pending:{cc_pair_id}:{document_id}"


def sync_revoke_pending_key(connector_id: int, user_id: UUID, document_id: str) -> str:
    """The pending key of a SYNC_CHECK revoke."""
    return f"personal_index:revoke_sync_pending:{connector_id}:{user_id}:{document_id}"


def revoke_node_pending_key(cc_pair_id: int, hierarchy_node_id: int) -> str:
    return f"personal_index:revoke_node_pending:{cc_pair_id}:{hierarchy_node_id}"


def recheck_document_cache_key(
    connector_id: int, user_id: UUID, document_id: str
) -> str:
    """The retrieval re-check cache key of one document (contracts 3.4)."""
    return f"personal_index:recheck:{connector_id}:{user_id}:d:{document_id}"


def recheck_node_cache_key(connector_id: int, user_id: UUID, raw_node_id: str) -> str:
    """The hierarchy re-check cache key of one node (contracts 3.4)."""
    return f"personal_index:recheck_node:{connector_id}:{user_id}:{raw_node_id}"


def forget_connector_recheck_answers(tenant_id: str, connector_id: int) -> None:
    """Deletes every cached re-check answer of the connector, for all users.
    Call after a commit that changes whose token answers (the connector's
    integration): an answer of the old integration must not keep a document
    for the rest of its TTL. A search already in flight can still write an
    answer, within RECHECK_BUDGET_S of the commit. A cache error only logs:
    the answers expire after RECHECK_CACHE_TTL_S."""
    cache = get_cache_backend(tenant_id=tenant_id)
    try:
        cache.delete_prefix(f"personal_index:recheck:{connector_id}:")
        cache.delete_prefix(f"personal_index:recheck_node:{connector_id}:")
    except CACHE_TRANSIENT_ERRORS:
        logger.exception(
            "Personal index: could not clear the re-check cache of connector %s",
            connector_id,
        )


def _claim_pending_keys[T: (str, int)](
    cache: CacheBackend, keys_by_item: dict[T, str]
) -> tuple[list[T], list[str]]:
    """SET NX each key. Returns the items whose key was new, and those keys.
    On a cache error, an item counts as new: a duplicate task is safe, a lost
    one is not."""
    new_items: list[T] = []
    new_keys: list[str] = []
    for item, key in keys_by_item.items():
        try:
            claimed = cache.set_if_absent(key, 1, ex=PENDING_TTL_S)
        except CACHE_TRANSIENT_ERRORS:
            logger.exception("Personal index: could not set a revoke pending key")
            claimed = True
        if claimed:
            new_items.append(item)
            new_keys.append(key)
    return new_items, new_keys


def _release_pending_keys(cache: CacheBackend, keys: Sequence[str]) -> None:
    for key in keys:
        try:
            cache.delete(key)
        except CACHE_TRANSIENT_ERRORS:
            logger.exception("Personal index: could not delete a revoke pending key")


def _send_revoke_task(task_name: str, kwargs: dict[str, Any]) -> None:
    # Imported here: the Celery workers import this module for its keys, and
    # they must not build the client app.
    from onyx.background.celery.versioned_apps.client import app as client_app

    client_app.send_task(
        task_name,
        kwargs=kwargs,
        queue=OnyxCeleryQueues.CONNECTOR_DELETION,
        priority=OnyxCeleryPriority.HIGH,
        ignore_result=True,
        expires=PENDING_TTL_S,
    )


def _claim_and_send[T: (str, int)](
    cache: CacheBackend,
    keys_by_item: dict[T, str],
    task_name: str,
    items_kwarg: str,
    kwargs: dict[str, Any],
) -> None:
    """Sets the pending keys and sends one task with the items whose key was
    new (as ``items_kwarg``). Errors are logged, not raised."""
    new_items, new_keys = _claim_pending_keys(cache, keys_by_item)
    if not new_items:
        return
    try:
        _send_revoke_task(task_name, {**kwargs, items_kwarg: new_items})
    except Exception:
        logger.exception(
            "Personal index: could not send %s: %s, %d items",
            task_name,
            {key: value for key, value in kwargs.items() if key != "tenant_id"},
            len(new_items),
        )
        # No task holds these keys, so the next REVOKED must send one.
        _release_pending_keys(cache, new_keys)


def handle_revoked(
    tenant_id: str,
    user_id: UUID,
    revoked: Sequence[tuple[CheckTarget, str]],
) -> None:
    """Called on the request path when the source says REVOKED for
    (target, document_id). Never writes Postgres or the document index.

    1. Adds every document to the user's exclusion set.
    2. USER_PAIR: sets the pending key per (pair, document) with SET NX, and
       sends ONE ``PERSONAL_INDEX_REVOKE_DOCUMENTS`` task per pair with the
       documents whose key was new.
    3. CONTENT_WINDOW: nothing more (no pair row exists).
    4. SYNC_CHECK: sets the pending key per (connector, user, document) with
       SET NX, and sends ONE ``PERSONAL_INDEX_REVOKE_SYNC_GRANT`` task per
       connector with the documents whose key was new.
    HIDDEN targets are never checked, so they are ignored.

    Errors are logged, not raised: the caller drops the chunks either way."""
    if not revoked:
        return
    add_excluded_documents(tenant_id, user_id, {doc_id for _, doc_id in revoked})

    documents_by_pair: dict[int, set[str]] = defaultdict(set)
    documents_by_sync_connector: dict[int, set[str]] = defaultdict(set)
    for target, document_id in revoked:
        if target.kind == CheckKind.SYNC_CHECK:
            documents_by_sync_connector[target.connector_id].add(document_id)
            continue
        if target.kind != CheckKind.USER_PAIR:
            continue
        if target.cc_pair_id is None:
            logger.error(
                "Personal index: a USER_PAIR target has no pair: connector=%s",
                target.connector_id,
            )
            continue
        documents_by_pair[target.cc_pair_id].add(document_id)
    if not documents_by_pair and not documents_by_sync_connector:
        return

    cache = get_cache_backend(tenant_id=tenant_id)
    for connector_id, document_ids in documents_by_sync_connector.items():
        _claim_and_send(
            cache,
            {
                document_id: sync_revoke_pending_key(connector_id, user_id, document_id)
                for document_id in sorted(document_ids)
            },
            OnyxCeleryTask.PERSONAL_INDEX_REVOKE_SYNC_GRANT,
            "document_ids",
            {
                "connector_id": connector_id,
                "user_id": str(user_id),
                "tenant_id": tenant_id,
            },
        )
    for cc_pair_id, document_ids in documents_by_pair.items():
        _claim_and_send(
            cache,
            {
                document_id: revoke_pending_key(cc_pair_id, document_id)
                for document_id in sorted(document_ids)
            },
            OnyxCeleryTask.PERSONAL_INDEX_REVOKE_DOCUMENTS,
            "document_ids",
            {"cc_pair_id": cc_pair_id, "tenant_id": tenant_id},
        )


def handle_revoked_hierarchy_nodes(
    tenant_id: str,
    user_id: UUID,  # noqa: ARG001
    cc_pair_id: int,
    hierarchy_node_ids: Sequence[int],
) -> None:
    """Called on the request path when the source says REVOKED for nodes whose
    only grant is the user's pair. Sets a pending key per (pair, node) and
    sends one ``PERSONAL_INDEX_REVOKE_NODES`` task with the new nodes. Errors
    are logged, not raised."""
    if not hierarchy_node_ids:
        return
    _claim_and_send(
        get_cache_backend(tenant_id=tenant_id),
        {
            node_id: revoke_node_pending_key(cc_pair_id, node_id)
            for node_id in sorted(set(hierarchy_node_ids))
        },
        OnyxCeleryTask.PERSONAL_INDEX_REVOKE_NODES,
        "hierarchy_node_ids",
        {"cc_pair_id": cc_pair_id, "tenant_id": tenant_id},
    )


def forget_revoked_answers_for_new_rows(
    db_session: Session,
    connector_id: int,
    credential_id: int,
    document_ids: Sequence[str],
) -> None:
    """Call after the commit that gives a pair new rows for these documents
    (for example the next index after a re-grant). For a USER pair, deletes
    the user's cached REVOKED answers and exclusion entries of the
    documents, so the next search asks the source again instead of hiding
    them for the rest of the TTL. Safe against a revoke at the same time:
    neither one is the access control, the re-check is (it reads the rows
    and asks the source). One call per batch. Logs cache errors."""
    if not document_ids:
        return
    pair = get_connector_credential_pair(db_session, connector_id, credential_id)
    if pair is None or pair.role != CCPairRole.USER or pair.creator_id is None:
        return
    tenant_id = get_current_tenant_id()
    cache = get_cache_backend(tenant_id=tenant_id)
    try:
        for document_id in document_ids:
            cache.delete_if_value(
                recheck_document_cache_key(connector_id, pair.creator_id, document_id),
                RECHECK_REVOKED,
            )
    except CACHE_TRANSIENT_ERRORS:
        logger.exception(
            "Personal index: could not clear the REVOKED answers of %d documents",
            len(document_ids),
        )
    remove_excluded_documents(tenant_id, pair.creator_id, document_ids)
