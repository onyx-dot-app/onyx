"""Personal index revoke tasks.

``handle_revoked`` sends these when a retrieval re-check gets REVOKED. Each
task checks again with the source before it changes anything: the user can
get access back between the search and the task (a re-share, then an index
run), and one wrong answer from the source must not remove a document. Only a
second REVOKED removes the pair's rows, through the batch cleanup that pruning
and connector deletion use. For a synced grant checked at search time
(SYNC_CHECK), a second REVOKED removes the user's email from the document's
``external_user_emails``."""

import time
from collections.abc import Callable, Collection, Sequence
from uuid import UUID

from celery import Task, shared_task
from celery.exceptions import Retry
from sqlalchemy.orm import Session

from ee.onyx.db.personal_index_revocation import (
    get_pair_claimed_raw_node_ids,
    get_pair_documents_for_recheck,
    get_sync_grant_documents_for_recheck,
    remove_pair_node_claims__no_commit,
    remove_user_emails_from_documents__no_commit,
)
from ee.onyx.personal_index.exclusion import (
    add_excluded_documents,
    remove_excluded_documents,
)
from ee.onyx.personal_index.revocation import (
    RECHECK_REVOKED,
    recheck_document_cache_key,
    recheck_node_cache_key,
    revoke_node_pending_key,
    revoke_pending_key,
    sync_revoke_pending_key,
)
from onyx.background.celery.apps.app_base import task_logger
from onyx.background.celery.tasks.shared.tasks import (
    DOCUMENT_BY_CC_PAIR_CLEANUP_MAX_RETRIES,
    LIGHT_SOFT_TIME_LIMIT,
    LIGHT_TIME_LIMIT,
    cleanup_documents_for_cc_pair,
)
from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CACHE_TRANSIENT_ERRORS
from onyx.configs.constants import DocumentSource, OnyxCeleryTask
from onyx.connectors.exceptions import CredentialExpiredError, CredentialInvalidError
from onyx.connectors.interfaces import PermissionRecheckConnector
from onyx.connectors.personal_index.build import build_recheck_connector
from onyx.connectors.personal_index.models import AccessResult, DocumentAccessCheck
from onyx.connectors.personal_index.token_source import (
    ConnectionTokenSource,
    UserTokenSource,
)
from onyx.db.connector import fetch_connector_by_id
from onyx.db.connector_credential_pair import get_connector_credential_pair_from_id
from onyx.db.document import mark_documents_as_modified__no_commit
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import ConnectorCredentialPairStatus
from onyx.db.hierarchy import (
    cleanup_unowned_hierarchy_nodes,
    get_node_ids_of_documents,
    remove_pair_claims_without_documents__no_commit,
)
from onyx.db.users import fetch_user_by_id
from onyx.indexing.document_write_lock import document_write_lock

# no-direct-redis: allow the hierarchy node cache is Redis-only, as in pruning
from onyx.redis.redis_hierarchy import invalidate_hierarchy_cache_for_source

# no-direct-redis: allow the hierarchy node cache is Redis-only, as in pruning
from onyx.redis.redis_pool import get_redis_client

# A failed exclusion write is a cache outage; wait for it to pass.
_EXCLUSION_RETRY_COUNTDOWN_S = 30
# The time for the source calls of one task, under the light soft time limit.
_SOURCE_CHECK_BUDGET_S = LIGHT_SOFT_TIME_LIMIT // 2
_HIERARCHY_CACHE_INVALIDATE_ATTEMPTS = 3


class _PairInfo:
    def __init__(
        self,
        connector_id: int,
        credential_id: int,
        user_id: UUID | None,
        source: DocumentSource,
        recheck: PermissionRecheckConnector,
    ) -> None:
        self.connector_id = connector_id
        self.credential_id = credential_id
        self.user_id = user_id
        self.source = source
        self.recheck = recheck


def _load_pair(cc_pair_id: int, tenant_id: str) -> _PairInfo | None:
    """None when the pair is gone or DELETING: its deletion removes the rows."""
    with get_session_with_current_tenant() as db_session:
        cc_pair = get_connector_credential_pair_from_id(
            db_session,
            cc_pair_id,
            eager_load_connector=True,
            eager_load_credential=True,
        )
        if cc_pair is None or cc_pair.status == ConnectorCredentialPairStatus.DELETING:
            return None
        connector = cc_pair.connector
        return _PairInfo(
            connector_id=cc_pair.connector_id,
            credential_id=cc_pair.credential_id,
            user_id=cc_pair.credential.user_id,
            source=connector.source,
            # Built inside the session; the source call runs after it closes.
            recheck=build_recheck_connector(
                connector, ConnectionTokenSource(tenant_id, cc_pair.credential_id)
            ),
        )


def _budget_spent(started: float, task_name: str, checked: int, total: int) -> bool:
    """The light worker runs tasks in threads, where the Celery time limits
    do not stop a task. Each source call has its own timeout; this bounds the
    number of calls."""
    if time.monotonic() - started < _SOURCE_CHECK_BUDGET_S:
        return False
    task_logger.warning(
        f"{task_name}: source check budget spent after {checked} of {total} ids; "
        "the rest count as UNKNOWN"
    )
    return True


def _check_in_batches[T](
    recheck: PermissionRecheckConnector,
    ids: Sequence[T],
    check: Callable[[Sequence[T]], dict[str, AccessResult]],
    label: str,
) -> dict[str, AccessResult]:
    """Calls ``check`` (a method of ``recheck``) in batches of the connector's
    ``recheck_batch_size``. Raises the credential errors. A missing id counts
    as UNKNOWN, also an id left when the time budget is spent."""
    results: dict[str, AccessResult] = {}
    batch_size = max(1, type(recheck).recheck_batch_size)
    started = time.monotonic()
    for start in range(0, len(ids), batch_size):
        if _budget_spent(started, label, start, len(ids)):
            break
        results.update(check(ids[start : start + batch_size]))
    return results


def _invalidate_hierarchy_cache(source: DocumentSource, cc_pair_id: int) -> None:
    """After the commit that deleted or moved nodes. The connector deletion
    tries as often; a failure leaves the cached ancestors until their TTL."""
    for attempt in range(_HIERARCHY_CACHE_INVALIDATE_ATTEMPTS):
        try:
            invalidate_hierarchy_cache_for_source(get_redis_client(), source)
            return
        except Exception:
            if attempt == _HIERARCHY_CACHE_INVALIDATE_ATTEMPTS - 1:
                task_logger.exception(
                    "Personal index revoke: could not invalidate the hierarchy "
                    f"cache: cc_pair={cc_pair_id}"
                )


def _commit_node_cleanup(
    db_session: Session, pair: _PairInfo, cc_pair_id: int
) -> list[str]:
    """Deletes the nodes that no pair claims any more and commits, then
    invalidates the hierarchy cache when a node changed. Returns the raw ids
    of the deleted nodes."""
    deleted_raw_ids, reparented = cleanup_unowned_hierarchy_nodes(
        db_session, pair.source, commit=False
    )
    db_session.commit()
    if deleted_raw_ids or reparented:
        _invalidate_hierarchy_cache(pair.source, cc_pair_id)
    return deleted_raw_ids


def _remove_claims_after_cleanup(
    pair: _PairInfo, parent_node_ids: set[int], cc_pair_id: int
) -> None:
    """Best effort: the documents are already gone, and the pair's next prune
    also removes the claims on folders the user can no longer see."""
    if not parent_node_ids:
        return
    try:
        with get_session_with_current_tenant() as db_session:
            removed = remove_pair_claims_without_documents__no_commit(
                db_session, pair.connector_id, pair.credential_id, parent_node_ids
            )
            deleted_raw_ids = _commit_node_cleanup(db_session, pair, cc_pair_id)
        if removed:
            task_logger.info(
                f"Personal index revoke: cc_pair={cc_pair_id} "
                f"claims_removed={len(removed)} nodes_deleted={len(deleted_raw_ids)}"
            )
    except Exception:
        task_logger.exception(
            f"Personal index revoke: hierarchy claim cleanup failed: cc_pair={cc_pair_id}"
        )


def _clear_revoke_keys(
    tenant_id: str,
    subject: str,
    *,
    pending_keys: Sequence[str],
    revoked_answer_keys: Sequence[str],
) -> None:
    """The end of a revoke task (documents or nodes of a pair, or a synced
    grant): deletes its pending keys, and the cached answers that still say
    REVOKED, so the next search checks those items again. A cache error only
    logs, with ``subject`` (for example ``cc_pair=5``): the keys expire."""
    cache = get_cache_backend(tenant_id=tenant_id)
    try:
        for key in pending_keys:
            cache.delete(key)
        for key in revoked_answer_keys:
            cache.delete_if_value(key, RECHECK_REVOKED)
    except CACHE_TRANSIENT_ERRORS:
        task_logger.exception(
            f"Personal index revoke: could not clear cache keys: {subject}"
        )


def _clear_document_keys(
    tenant_id: str,
    cc_pair_id: int,
    document_ids: Sequence[str],
    pair: _PairInfo | None,
    removed: Collection[str],
) -> None:
    """Deletes the pending keys of every document of the task.

    ``removed``: the revoked documents that the pair no longer holds (the
    task removed the row or deleted the document, or an earlier run did).
    They keep their exclusion entry and cached REVOKED answer for a full
    TTL: their chunks can still name the user until the index update or
    delete is visible. Any other document (GRANTED, UNKNOWN or a credential
    error while the pair holds it; a document that was gone before the task
    read it) loses both, so the next search checks it again and the next
    REVOKED sends a new task."""
    not_removed = [doc_id for doc_id in document_ids if doc_id not in removed]
    _clear_revoke_keys(
        tenant_id,
        f"cc_pair={cc_pair_id}",
        pending_keys=[
            revoke_pending_key(cc_pair_id, document_id) for document_id in document_ids
        ],
        revoked_answer_keys=(
            [
                recheck_document_cache_key(pair.connector_id, pair.user_id, doc_id)
                for doc_id in not_removed
            ]
            if pair is not None and pair.user_id is not None
            else []
        ),
    )
    if pair is not None and pair.user_id is not None:
        if removed:
            add_excluded_documents(tenant_id, pair.user_id, set(removed))
        remove_excluded_documents(tenant_id, pair.user_id, not_removed)


def _revoked_not_held(pair: _PairInfo, revoked: list[str], cc_pair_id: int) -> set[str]:
    """The revoked documents that the pair no longer holds, read after the
    cleanup settled: a cleanup can stop before or after it unlinks a
    document. A document that the cleanup deleted has no row, so it counts
    as removed and keeps its exclusion until the index delete is visible. When the read fails, every revoked document counts: its
    exclusion then stays for a TTL."""
    try:
        with get_session_with_current_tenant() as db_session:
            held = {
                row.document_id
                for row in get_pair_documents_for_recheck(
                    db_session, pair.connector_id, pair.credential_id, revoked
                )
                if row.held_by_pair
            }
    except Exception:
        task_logger.exception(
            f"Personal index revoke: could not read the held documents: cc_pair={cc_pair_id}"
        )
        return set(revoked)
    return set(revoked) - held


def revoke_documents(
    task: Task, cc_pair_id: int, document_ids: list[str], tenant_id: str
) -> None:
    pair: _PairInfo | None = None
    removed: set[str] = set()
    revoked: list[str] = []
    retrying = False
    try:
        pair = _load_pair(cc_pair_id, tenant_id)
        if pair is None:
            task_logger.info(
                f"Personal index revoke: pair gone or deleting: cc_pair={cc_pair_id}"
            )
            return
        with get_session_with_current_tenant() as db_session:
            rows = get_pair_documents_for_recheck(
                db_session, pair.connector_id, pair.credential_id, document_ids
            )
        checks: dict[str, DocumentAccessCheck] = {}
        unheld: list[str] = []
        node_ids: dict[str, int | None] = {}
        for row in rows:
            check = DocumentAccessCheck(document_id=row.document_id)
            node_ids[row.document_id] = row.parent_hierarchy_node_id
            if row.held_by_pair:
                checks[row.document_id] = check
            else:
                unheld.append(row.document_id)
        removed.update(unheld)

        if checks:
            try:
                results = _check_in_batches(
                    pair.recheck,
                    list(checks.values()),
                    pair.recheck.check_document_access,
                    "Personal index document check",
                )
            except (CredentialExpiredError, CredentialInvalidError):
                # A broken token says nothing about the documents: keep the rows.
                task_logger.info(
                    f"Personal index revoke: credential error, rows kept: cc_pair={cc_pair_id}"
                )
                results = {}
            revoked = [
                document_id
                for document_id in checks
                if results.get(document_id) == AccessResult.REVOKED
            ]
            task_logger.info(
                f"Personal index revoke: cc_pair={cc_pair_id} checked={len(checks)} "
                f"revoked={len(revoked)} "
                f"granted={sum(1 for r in results.values() if r == AccessResult.GRANTED)}"
            )
        # A retry runs after a cleanup that unlinked documents and then
        # failed: those documents are not held any more, but their index
        # update may not have run. The cleanup writes it again.
        to_clean = revoked + (unheld if task.request.retries else [])
        if not to_clean:
            return
        # Covers the documents for the retry countdowns too. With no entry,
        # do not unlink: retry the task. When the retries run out, the pair
        # still holds the revoked documents: they lose their keys, and the
        # next search checks them again. The finally block reads which
        # revoked documents the pair still holds.
        if pair.user_id is not None and not add_excluded_documents(
            tenant_id, pair.user_id, set(to_clean)
        ):
            raise task.retry(countdown=_EXCLUSION_RETRY_COUNTDOWN_S)
        parent_node_ids = {
            node_id
            for document_id in to_clean
            if (node_id := node_ids.get(document_id)) is not None
        }
        # A document that is itself a node (a page) loses the claim on its
        # node too when the pair holds nothing under it. Read before the
        # cleanup: it can delete the document and unlink the node.
        with get_session_with_current_tenant() as db_session:
            parent_node_ids |= get_node_ids_of_documents(db_session, to_clean)
        try:
            cleaned = cleanup_documents_for_cc_pair(
                task,
                to_clean,
                pair.connector_id,
                pair.credential_id,
                tenant_id,
                prune_cc_pair_id=None,
            )
        finally:
            # Also after a partial cleanup that retries: it can delete a
            # document, and the retry reads only the documents that exist, so
            # it no longer knows that document's parent. A node under which
            # the pair still holds a document keeps its claim.
            _remove_claims_after_cleanup(pair, parent_node_ids, cc_pair_id)
        if not cleaned:
            # Nothing to do, a soft time limit or the last retry (the
            # reconciliation fallback unlinks the documents). The index
            # update is not confirmed: the finally block renews the entries
            # of the documents that the pair no longer holds, and the
            # re-check drops them while Postgres grants the user nothing.
            task_logger.warning(
                f"Personal index revoke: cleanup did not finish: cc_pair={cc_pair_id} "
                f"documents={len(to_clean)}"
            )
            return
    except Retry:
        # The cleanup retries this task; it still holds the keys.
        retrying = True
        raise
    finally:
        if not retrying:
            if pair is not None and revoked:
                removed |= _revoked_not_held(pair, revoked, cc_pair_id)
            _clear_document_keys(tenant_id, cc_pair_id, document_ids, pair, removed)


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.PERSONAL_INDEX_REVOKE_DOCUMENTS,
    bind=True,
    ignore_result=True,
    max_retries=DOCUMENT_BY_CC_PAIR_CLEANUP_MAX_RETRIES,
    soft_time_limit=LIGHT_SOFT_TIME_LIMIT,
    time_limit=LIGHT_TIME_LIMIT,
)
def personal_index_revoke_documents_task(
    self: Task, *, cc_pair_id: int, document_ids: list[str], tenant_id: str
) -> None:
    """The source said REVOKED for these documents of the user pair. Check
    again (no cache): GRANTED, UNKNOWN or a credential error keep the rows;
    REVOKED removes them through the batch cleanup. Then delete the pending
    keys, exclusion entries and cached REVOKED answers."""
    revoke_documents(self, cc_pair_id, document_ids, tenant_id)


def revoke_nodes(
    cc_pair_id: int, hierarchy_node_ids: list[int], tenant_id: str
) -> None:
    pair: _PairInfo | None = None
    raw_ids: dict[int, str] = {}
    try:
        pair = _load_pair(cc_pair_id, tenant_id)
        if pair is None:
            return
        with get_session_with_current_tenant() as db_session:
            raw_ids = get_pair_claimed_raw_node_ids(
                db_session, pair.connector_id, pair.credential_id, hierarchy_node_ids
            )
        if not raw_ids:
            return
        try:
            results = _check_in_batches(
                pair.recheck,
                sorted(set(raw_ids.values())),
                pair.recheck.check_hierarchy_node_access,
                "Personal index node check",
            )
        except (CredentialExpiredError, CredentialInvalidError):
            task_logger.info(
                f"Personal index node revoke: credential error, claims kept: cc_pair={cc_pair_id}"
            )
            return
        revoked = [
            node_id
            for node_id, raw_id in raw_ids.items()
            if results.get(raw_id) == AccessResult.REVOKED
        ]
        if not revoked:
            return
        with get_session_with_current_tenant() as db_session:
            remove_pair_node_claims__no_commit(
                db_session, pair.connector_id, pair.credential_id, revoked
            )
            deleted_raw_ids = _commit_node_cleanup(db_session, pair, cc_pair_id)
        task_logger.info(
            f"Personal index node revoke: cc_pair={cc_pair_id} "
            f"claims_removed={len(revoked)} nodes_deleted={len(deleted_raw_ids)}"
        )
    finally:
        _clear_revoke_keys(
            tenant_id,
            f"cc_pair={cc_pair_id}",
            pending_keys=[
                revoke_node_pending_key(cc_pair_id, node_id)
                for node_id in hierarchy_node_ids
            ],
            revoked_answer_keys=(
                [
                    recheck_node_cache_key(pair.connector_id, pair.user_id, raw_id)
                    for raw_id in raw_ids.values()
                ]
                if pair is not None and pair.user_id is not None
                else []
            ),
        )


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.PERSONAL_INDEX_REVOKE_NODES,
    bind=True,
    ignore_result=True,
    soft_time_limit=LIGHT_SOFT_TIME_LIMIT,
    time_limit=LIGHT_TIME_LIMIT,
)
def personal_index_revoke_nodes_task(
    self: Task,  # noqa: ARG001
    *,
    cc_pair_id: int,
    hierarchy_node_ids: list[int],
    tenant_id: str,
) -> None:
    """The source said REVOKED for these hierarchy nodes of the user pair.
    Check again; still REVOKED: remove the pair's claims on the nodes, then
    delete nodes that no pair claims."""
    revoke_nodes(cc_pair_id, hierarchy_node_ids, tenant_id)


class _SyncCheckInfo:
    def __init__(
        self, user_emails: list[str], recheck: PermissionRecheckConnector
    ) -> None:
        self.user_emails = user_emails
        self.recheck = recheck


def _load_sync_check(
    connector_id: int, user_id: UUID, tenant_id: str
) -> _SyncCheckInfo | None:
    """None when the connector or the user is gone, or the connector no
    longer checks at search time: then nothing is removed."""
    with get_session_with_current_tenant() as db_session:
        connector = fetch_connector_by_id(connector_id, db_session)
        if (
            connector is None
            or not connector.search_time_check
            or connector.integration_id is None
        ):
            return None
        user = fetch_user_by_id(db_session, user_id)
        if user is None:
            return None
        return _SyncCheckInfo(
            user_emails=[user.email, *user.prior_emails],
            # Built inside the session; the source call runs after it closes.
            recheck=build_recheck_connector(
                connector,
                UserTokenSource(tenant_id, connector.integration_id, user_id),
            ),
        )


def _clear_sync_keys(
    tenant_id: str,
    connector_id: int,
    user_id: UUID,
    document_ids: Sequence[str],
    not_revoked: Sequence[str],
    removed: Sequence[str],
) -> None:
    """Deletes the pending keys of every document of the task.

    A document whose second check did not say REVOKED (GRANTED, UNKNOWN, a
    credential error) loses its cached REVOKED answer and its exclusion
    entry, so the next search checks it again. A document whose email was
    removed stays in the exclusion set for a full TTL: its chunks keep the old
    ACL until the metadata sync writes them. The re-check drops such a
    document in any case: no pair grants it to the user in Postgres
    (``ungranted``), so a lost entry exposes nothing. Any other document
    (not checked: the ACL names the user only through a group, or the check
    is off) keeps both until they expire, so a search does not send a task
    each time."""
    _clear_revoke_keys(
        tenant_id,
        f"connector={connector_id}",
        pending_keys=[
            sync_revoke_pending_key(connector_id, user_id, document_id)
            for document_id in document_ids
        ],
        revoked_answer_keys=[
            recheck_document_cache_key(connector_id, user_id, document_id)
            for document_id in not_revoked
        ],
    )
    add_excluded_documents(tenant_id, user_id, set(removed))
    remove_excluded_documents(tenant_id, user_id, not_revoked)


def revoke_sync_grant(
    connector_id: int, user_id: UUID, document_ids: list[str], tenant_id: str
) -> None:
    not_revoked: list[str] = []
    removed: list[str] = []
    try:
        try:
            info = _load_sync_check(connector_id, user_id, tenant_id)
        except ValueError:
            task_logger.exception(
                f"Personal index sync revoke: no re-check connector: connector={connector_id}"
            )
            return
        if info is None:
            task_logger.info(
                f"Personal index sync revoke: connector, user or check gone: connector={connector_id}"
            )
            return
        with get_session_with_current_tenant() as db_session:
            rows = get_sync_grant_documents_for_recheck(
                db_session, connector_id, document_ids, info.user_emails
            )
        checks = {
            row.document_id: DocumentAccessCheck(document_id=row.document_id)
            for row in rows
        }
        if not checks:
            return

        try:
            results = _check_in_batches(
                info.recheck,
                list(checks.values()),
                info.recheck.check_document_access,
                "Personal index document check",
            )
        except (CredentialExpiredError, CredentialInvalidError):
            # A broken token says nothing about the documents: keep the ACL.
            task_logger.info(
                f"Personal index sync revoke: credential error, ACL kept: connector={connector_id}"
            )
            not_revoked = list(checks)
            return
        revoked = [
            document_id
            for document_id in checks
            if results.get(document_id) == AccessResult.REVOKED
        ]
        not_revoked = [
            document_id for document_id in checks if document_id not in revoked
        ]
        if revoked:
            with document_write_lock(tenant_id, revoked) as confirm_held:
                with get_session_with_current_tenant() as db_session:
                    removed = remove_user_emails_from_documents__no_commit(
                        db_session, revoked, info.user_emails
                    )
                    if removed:
                        # The metadata sync writes the new ACL to the index.
                        mark_documents_as_modified__no_commit(removed, db_session)
                    confirm_held()
                    db_session.commit()
        task_logger.info(
            f"Personal index sync revoke: connector={connector_id} checked={len(checks)} "
            f"revoked={len(revoked)} removed={len(removed)}"
        )
    finally:
        _clear_sync_keys(
            tenant_id,
            connector_id,
            user_id,
            document_ids,
            not_revoked,
            removed,
        )


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.PERSONAL_INDEX_REVOKE_SYNC_GRANT,
    bind=True,
    ignore_result=True,
    soft_time_limit=LIGHT_SOFT_TIME_LIMIT,
    time_limit=LIGHT_TIME_LIMIT,
)
def personal_index_revoke_sync_grant_task(
    self: Task,  # noqa: ARG001
    *,
    connector_id: int,
    user_id: str,
    document_ids: list[str],
    tenant_id: str,
) -> None:
    """The source said REVOKED for these documents, which a perm-synced pair
    of a connector with a search-time check grants the user. Check again with
    the user's own sign-in (no cache). Still REVOKED: remove every email of
    the user from each document's ``external_user_emails`` and mark it
    modified, so the metadata sync writes the index. GRANTED, UNKNOWN or a
    credential error keep the ACL. The next permission sync writes the field
    again from the source."""
    revoke_sync_grant(connector_id, UUID(user_id), document_ids, tenant_id)
