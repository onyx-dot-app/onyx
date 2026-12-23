"""The personal index retrieval re-check.

A chunk whose document's only grant is the user's own user pair is kept only
when the source confirms, with the user's token, that the user can still read
the document. So is a chunk whose only grant is a synced grant of a connector
with a search-time check (SYNC_CHECK), with the user's own connection on the
connector's integration. The query path only reads: a REVOKED answer hands the document
to the revoke task (handle_revoked), which writes off the request path. Every
other outcome leaves the index as it is."""

import time
from collections import defaultdict
from collections.abc import Callable, Sequence
from contextlib import nullcontext
from functools import partial
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from ee.onyx.configs.app_configs import PERSONAL_INDEX_RECHECK_BUDGET_S
from ee.onyx.db.personal_index_recheck import (
    get_connectors_for_recheck,
    get_window_content_pair_ids,
)
from ee.onyx.personal_index.check_target import CheckKind, CheckTarget
from ee.onyx.personal_index.recheck.cache import cache_results, get_cached_results
from ee.onyx.personal_index.recheck.notices import (
    DroppedDocument,
    NoticeConnector,
    build_recheck_notices,
)
from ee.onyx.personal_index.recheck.selection import (
    CheckSelection,
    select_check_targets,
)
from ee.onyx.personal_index.revocation import (
    handle_revoked,
    recheck_document_cache_key,
)
from onyx.cache.factory import get_cache_backend
from onyx.configs.constants import DocumentSource
from onyx.connectors.exceptions import CredentialExpiredError, CredentialInvalidError
from onyx.connectors.interfaces import PermissionRecheckConnector
from onyx.connectors.personal_index.build import build_recheck_connector
from onyx.connectors.personal_index.models import AccessResult, DocumentAccessCheck
from onyx.connectors.personal_index.token_source import (
    ConnectionTokenSource,
    IntegrationTokenSource,
    UserTokenSource,
)
from onyx.context.search.models import (
    InferenceChunk,
    RecheckNotice,
    RecheckNoticeReason,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import IntegrationConnectionStatus
from onyx.db.integration_connection import get_connection
from onyx.db.models import User
from onyx.utils.logger import setup_logger
from onyx.utils.threadpool_concurrency import run_functions_tuples_in_parallel
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

RECHECK_BUDGET_S: float = PERSONAL_INDEX_RECHECK_BUDGET_S

# Sources whose documents have no pair rows by design: user files and chat
# artifacts are indexed with their own access, not through a pair.
_SOURCES_WITHOUT_PAIRS = frozenset(
    {DocumentSource.USER_FILE, DocumentSource.CHAT_ARTIFACT}
)


def _has_pairs_by_design(chunk: InferenceChunk) -> bool:
    """Federated results are never indexed, so they have no pair rows."""
    return not chunk.is_federated and chunk.source_type not in _SOURCES_WITHOUT_PAIRS


class _TargetConnector(BaseModel):
    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    notice: NoticeConnector
    # None when the re-check connector could not be built: its documents are
    # UNKNOWN.
    recheck_connector: PermissionRecheckConnector | None
    # A SYNC_CHECK target, and the user has no connection on its
    # integration: its documents drop with a NOT_CONNECTED notice.
    not_connected: bool = False


class SourceAnswer(BaseModel):
    results: dict[str, AccessResult] = Field(default_factory=dict)
    credential_error: bool = False


class _Batch(BaseModel):
    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    target: CheckTarget
    connector: PermissionRecheckConnector
    checks: list[DocumentAccessCheck]


def _token_source(
    target: CheckTarget, user_id: UUID, tenant_id: str
) -> IntegrationTokenSource:
    if target.kind == CheckKind.USER_PAIR:
        if target.credential_id is None:
            raise RuntimeError("Bug: a USER_PAIR target has no credential")
        return ConnectionTokenSource(tenant_id, target.credential_id)
    if target.kind in (CheckKind.CONTENT_WINDOW, CheckKind.SYNC_CHECK):
        return UserTokenSource(tenant_id, target.integration_id, user_id)
    raise RuntimeError(f"Bug: a {target.kind} target is never sent to the source")


def _build_target_connectors(
    db_session: Session, selection: CheckSelection, user_id: UUID, tenant_id: str
) -> dict[CheckTarget, _TargetConnector]:
    """Builds one re-check connector per target, before any source call, so
    no session stays open across a source call. A target whose connector was
    deleted after the selection gets none: its documents drop."""
    targets = set(selection.targets.values())
    connectors = get_connectors_for_recheck(
        db_session, {target.connector_id for target in targets}
    )
    built: dict[CheckTarget, _TargetConnector] = {}
    for target in targets:
        connector = connectors.get(target.connector_id)
        if connector is None:
            continue
        notice = NoticeConnector(name=connector.name, source=connector.source)
        recheck_connector: PermissionRecheckConnector | None = None
        if target.kind == CheckKind.SYNC_CHECK and (
            get_connection(db_session, target.integration_id, user_id) is None
        ):
            built[target] = _TargetConnector(
                notice=notice, recheck_connector=None, not_connected=True
            )
            continue
        if target.kind != CheckKind.HIDDEN:
            try:
                recheck_connector = build_recheck_connector(
                    connector, _token_source(target, user_id, tenant_id)
                )
            except Exception:
                logger.exception(
                    "Personal index re-check: could not build the re-check connector for connector %s",
                    target.connector_id,
                )
        built[target] = _TargetConnector(
            notice=notice, recheck_connector=recheck_connector
        )
    return built


def _call_source(
    check: Callable[[], dict[str, AccessResult]], item_count: int
) -> SourceAnswer:
    try:
        return SourceAnswer(results=check())
    except (CredentialExpiredError, CredentialInvalidError):
        return SourceAnswer(credential_error=True)
    except Exception:
        logger.exception(
            "Personal index re-check: the source check failed for %d items",
            item_count,
        )
        return SourceAnswer()


def run_source_checks(
    checks: Sequence[tuple[Callable[[], dict[str, AccessResult]], int]],
) -> list[SourceAnswer | None]:
    """Runs each (source call, item count) in parallel, within
    RECHECK_BUDGET_S. None for a call that did not answer in time; its thread
    is abandoned. The hierarchy re-check uses it too."""
    if not checks:
        return []
    return run_functions_tuples_in_parallel(
        [(_call_source, check) for check in checks],
        allow_failures=True,
        timeout=RECHECK_BUDGET_S,
        timeout_callback=lambda _index, _func, _args: None,
    )


class _Decisions(BaseModel):
    dropped_document_ids: set[str] = Field(default_factory=set)
    noticed: list[DroppedDocument] = Field(default_factory=list)
    revoked: list[tuple[CheckTarget, str]] = Field(default_factory=list)

    def drop(
        self,
        target: CheckTarget,
        document_ids: Sequence[str],
        reason: RecheckNoticeReason | None,
    ) -> None:
        self.dropped_document_ids.update(document_ids)
        if target.kind == CheckKind.CONTENT_WINDOW:
            # In the window every content-pair document that matches the
            # query is a candidate, also the ones the user cannot read. A
            # notice from them would tell the user that, or how many, such
            # documents match. window_notices reports the window instead.
            reason = None
        if reason is not None:
            self.noticed.extend(
                DroppedDocument(target=target, reason=reason, document_id=document_id)
                for document_id in document_ids
            )


def _decide(
    selection: CheckSelection,
    connectors: dict[CheckTarget, _TargetConnector],
    user: User,
) -> _Decisions:
    decisions = _Decisions()
    documents_by_target: dict[CheckTarget, list[str]] = defaultdict(list)
    for document_id, target in selection.targets.items():
        documents_by_target[target].append(document_id)

    cache = get_cache_backend()
    # target -> document_id -> cache key, for the targets sent to the source.
    cache_keys: dict[CheckTarget, dict[str, str]] = {}
    known: dict[str, AccessResult] = {}
    batches: list[_Batch] = []
    for target, document_ids in documents_by_target.items():
        if (
            user.is_anonymous
            or target.kind == CheckKind.HIDDEN
            or target not in connectors
        ):
            decisions.drop(target, document_ids, reason=None)
            continue
        if connectors[target].not_connected:
            decisions.drop(target, document_ids, RecheckNoticeReason.NOT_CONNECTED)
            continue
        connector = connectors[target].recheck_connector
        if connector is None:
            decisions.drop(target, document_ids, RecheckNoticeReason.UNKNOWN)
            continue
        keys = {
            document_id: recheck_document_cache_key(
                target.connector_id, user.id, document_id
            )
            for document_id in document_ids
        }
        cache_keys[target] = keys
        known.update(get_cached_results(cache, set(keys.values())))
        pending = [
            selection.checks[document_id]
            for document_id, cache_key in keys.items()
            if cache_key not in known
        ]
        size = max(type(connector).recheck_batch_size, 1)
        batches.extend(
            _Batch(target=target, connector=connector, checks=pending[i : i + size])
            for i in range(0, len(pending), size)
        )
    cached_count = len(known)

    start = time.monotonic()
    answers = run_source_checks(
        [
            (
                partial(batch.connector.check_document_access, batch.checks),
                len(batch.checks),
            )
            for batch in batches
        ]
    )
    elapsed = time.monotonic() - start

    credential_error_targets: set[CheckTarget] = set()
    fresh: dict[str, AccessResult] = {}
    for batch, answer in zip(batches, answers, strict=True):
        if answer is not None and answer.credential_error:
            credential_error_targets.add(batch.target)
            continue
        results = answer.results if answer is not None else {}
        keys = cache_keys[batch.target]
        for check in batch.checks:
            fresh[keys[check.document_id]] = results.get(
                check.document_id, AccessResult.UNKNOWN
            )
    cache_results(cache, fresh)

    for target, keys in cache_keys.items():
        if target in credential_error_targets:
            decisions.drop(target, list(keys), RecheckNoticeReason.CREDENTIAL_ERROR)
            # Another batch of the target can have answered REVOKED.
            decisions.revoked.extend(
                (target, document_id)
                for document_id, cache_key in keys.items()
                if fresh.get(cache_key) == AccessResult.REVOKED
            )
            continue
        for document_id, cache_key in keys.items():
            result = fresh.get(cache_key) or known.get(cache_key, AccessResult.UNKNOWN)
            if result == AccessResult.GRANTED:
                continue
            if result == AccessResult.REVOKED:
                decisions.drop(target, [document_id], RecheckNoticeReason.REVOKED)
                # Also a cached answer: its pending key stops a second task,
                # and a send that failed is tried again.
                decisions.revoked.append((target, document_id))
                continue
            decisions.drop(target, [document_id], RecheckNoticeReason.UNKNOWN)

    if batches or cached_count:
        logger.info(
            "Personal index re-check: %d documents, %d cache hits, %d source checks in %d batches, %d dropped, %.2fs",
            len(selection.targets),
            cached_count,
            sum(len(batch.checks) for batch in batches),
            len(batches),
            len(decisions.dropped_document_ids),
            elapsed,
        )
    return decisions


def recheck_document_ids(
    user: User,
    document_ids: Sequence[str],
    notices: list[RecheckNotice] | None,
    *,
    db_session: Session | None = None,
) -> set[str]:
    """The personal index re-check of connector documents. Returns the IDs
    to keep; the caller drops every other ID it passed.

    1. select_check_targets. An outright grant: keep.
    2. A document with no pair row left (an orphan of a cleanup or a
       connector deletion), or whose pair rows grant the user nothing now:
       drop, no notice (fail closed; only stale chunks match it).
    3. HIDDEN: drop with no source call and no notice (hidden from chat, or
       the user's own pair is not granting).
    4. Cache lookup per (connector, user, document).
    5. The rest: one batch per target connector (split at its
       recheck_batch_size), all in parallel, within RECHECK_BUDGET_S.
    6. GRANTED: keep, cache. REVOKED (also cached): drop, cache,
       handle_revoked, notice.
       UNKNOWN or past the budget: drop, notice. Credential error: drop every
       document of the target, CREDENTIAL_ERROR notice. A SYNC_CHECK target
       whose user has no connection on the integration: drop with no source
       call, NOT_CONNECTED notice (Connect). CONTENT_WINDOW targets: no
       notice (see window_notices).
    The anonymous user loses every document that has a target. Appends the
    notices to ``notices`` when it is not None.

    Pass only documents that a pair should hold. User files, chat artifacts
    and federated results have no pair rows by design, so they would drop as
    orphans; run_personal_index_recheck leaves them out by their chunk
    fields. Hierarchy node documents (F8) are always connector documents.

    Runs the selection on ``db_session`` when the caller holds one, so a
    request needs one pooled connection, not two; that connection then stays
    checked out (read-only) during the source calls. With no ``db_session``,
    opens its own short session on the current tenant and closes it before
    any source call. The caller should not hold row locks while it waits up
    to RECHECK_BUDGET_S.

    The personal-index flag does not gate this: the check fails closed, so it
    runs whenever a user pair exists, also after the flag is turned off. The
    flag gates only creating user pairs. With no user pair the selection
    query finds no target, and only documents with no grant drop."""
    unique_ids = list(dict.fromkeys(document_ids))
    if not unique_ids:
        return set()
    tenant_id = get_current_tenant_id()
    with (
        nullcontext(db_session)
        if db_session is not None
        else get_session_with_current_tenant()
    ) as session:
        selection = select_check_targets(session, user, unique_ids)
        if not selection.targets and not selection.unlinked and not selection.ungranted:
            return set(unique_ids)
        connectors = _build_target_connectors(session, selection, user.id, tenant_id)

    decisions = _decide(selection, connectors, user)
    if selection.unlinked:
        logger.warning(
            "Personal index re-check: dropped %d documents that no pair holds",
            len(selection.unlinked),
        )
        decisions.dropped_document_ids.update(selection.unlinked)
    if selection.ungranted:
        logger.info(
            "Personal index re-check: dropped %d documents that no pair grants the user",
            len(selection.ungranted),
        )
        decisions.dropped_document_ids.update(selection.ungranted)

    # Logs its errors and never raises: the documents are dropped either way.
    handle_revoked(tenant_id, user.id, decisions.revoked)
    if notices is not None:
        notices.extend(
            build_recheck_notices(
                decisions.noticed,
                {
                    target.connector_id: built.notice
                    for target, built in connectors.items()
                },
            )
        )
    return set(unique_ids) - decisions.dropped_document_ids


def window_notices(db_session: Session, user: User) -> list[RecheckNotice]:
    """Stack B: one FIRST_LISTING notice per template where the user is in
    the window before their first listing, and a CREDENTIAL_ERROR notice
    when the user's connection on its integration is gone or needs a
    reconnect. No count. They come from the user's window state, not from
    the results, so they are the same for every search of the user and do
    not tell whether a document the user cannot read matched."""
    if user.is_anonymous:
        return []
    window = get_window_content_pair_ids(db_session, user.id)
    connectors = get_connectors_for_recheck(db_session, window.keys())
    notices: list[RecheckNotice] = []
    for connector_id in sorted(window):
        connector = connectors[connector_id]
        if connector.integration_id is None:
            raise RuntimeError(
                f"Bug: template {connector_id} has a content pair but no integration"
            )
        reasons = [RecheckNoticeReason.FIRST_LISTING]
        connection = get_connection(db_session, connector.integration_id, user.id)
        if (
            connection is None
            or connection.status != IntegrationConnectionStatus.CONNECTED
        ):
            reasons.append(RecheckNoticeReason.CREDENTIAL_ERROR)
        notices.extend(
            RecheckNotice(
                source=connector.source,
                connector_id=connector_id,
                connector_name=connector.name,
                integration_id=connector.integration_id,
                reason=reason,
                document_count=None,
            )
            for reason in reasons
        )
    return notices


def run_personal_index_recheck(
    chunks: list[InferenceChunk],
    user: User,
    notices: list[RecheckNotice] | None,
) -> list[InferenceChunk]:
    """recheck_document_ids for the chunks' connector documents. Chunks of
    user files, chat artifacts and federated results pass through: they have
    no pair rows by design. Keeps the input order. With ``notices``, also
    appends window_notices, also when there are no chunks."""
    if notices is not None and not user.is_anonymous:
        with get_session_with_current_tenant() as db_session:
            notices.extend(window_notices(db_session, user))
    document_ids = [
        chunk.document_id for chunk in chunks if _has_pairs_by_design(chunk)
    ]
    if not document_ids:
        return chunks
    kept = recheck_document_ids(user, document_ids, notices)
    return [
        chunk
        for chunk in chunks
        if not _has_pairs_by_design(chunk) or chunk.document_id in kept
    ]
