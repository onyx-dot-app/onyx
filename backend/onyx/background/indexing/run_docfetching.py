import sys
import time
import traceback
from collections.abc import Callable, Collection, Generator, Iterable
from datetime import datetime, timedelta, timezone
from typing import Any, TypeVar, cast

import sentry_sdk
from celery import Celery
from sqlalchemy.orm import Session

from onyx.access.access import (
    apply_email_aliases_for_indexing_write,
    source_fetches_permissions_on_every_index,
    source_should_fetch_permissions_during_indexing,
)
from onyx.background.indexing.checkpointing_utils import (
    attempt_config_differs,
    check_checkpoint_size,
    get_latest_valid_checkpoint,
    save_checkpoint,
)
from onyx.background.indexing.listing_backpressure import ListingBackpressure
from onyx.background.indexing.listing_only import (
    ListingRecord,
    connector_can_list_only,
    ensure_listing_workspace,
    listing_only_content_pair,
    remove_unlisted_rows,
)
from onyx.background.indexing.memory_tracer import MemoryTracer
from onyx.cache.interface import CacheLockAcquisitionError, CacheLockLostError
from onyx.configs.app_configs import (
    INDEX_BATCH_SIZE,
    INDEXING_SIZE_WARNING_THRESHOLD,
    INDEXING_TRACER_INTERVAL,
    INTEGRATION_TESTS_MODE,
    LEAVE_CONNECTOR_ACTIVE_ON_INITIALIZATION_FAILURE,
    MAX_FILE_SIZE_BYTES,
    PERSISTENT_INDEXING,
    POLL_CONNECTOR_OFFSET,
)
from onyx.configs.constants import (
    DocumentSource,
    NotificationType,
    OnyxCeleryPriority,
    OnyxCeleryQueues,
    OnyxCeleryTask,
)
from onyx.connectors.capability_checks.recorder import (
    record_blocking_validation_outcome,
)
from onyx.connectors.config_hash import compute_connector_config_hash
from onyx.connectors.connector_runner import ConnectorRunner
from onyx.connectors.event_inbox.connector import EventInboxConnector
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    CredentialInvalidError,
    UnexpectedValidationError,
)
from onyx.connectors.factory import (
    instantiate_connector,
    source_new_parent_backfill,
)
from onyx.connectors.interfaces import (
    CT,
    BaseConnector,
    CheckpointedConnector,
    CheckpointedSlimConnector,
    NewParentBackfillConnector,
    Resolver,
)
from onyx.connectors.models import (
    ConnectorCheckpoint,
    ConnectorFailure,
    ConnectorStopSignal,
    Document,
    HierarchyNode,
    SlimDocumentStub,
    TextSection,
)
from onyx.connectors.personal_index.token_source import (
    TokenRefreshPendingError,
    rejected_token_kind,
    report_rejected_token,
)
from onyx.db.backfill_models import NewParentBackfill
from onyx.db.connector import mark_ccpair_with_indexing_trigger
from onyx.db.connector_alerts import notify_admins_of_connector_alert
from onyx.db.connector_credential_pair import (
    get_connector_credential_pair_from_id,
    get_last_successful_attempt_poll_range_end,
    update_connector_credential_pair,
)
from onyx.db.constants import CONNECTOR_VALIDATION_ERROR_MESSAGE_PREFIX
from onyx.db.document import (
    add_pair_rows_for_unchanged__no_commit,
    get_content_indexed_document_ids,
    get_unchanged_document_ids,
    mark_cc_pair_documents_for_sync__no_commit,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    AccessType,
    CapabilityCheckTrigger,
    CCPairRole,
    ConnectorCredentialPairStatus,
    IndexingMode,
    IndexingStatus,
    IndexModelStatus,
)
from onyx.db.file_record import retag_staged_files_to_attempt__no_commit
from onyx.db.hierarchy import persist_hierarchy_nodes_for_cc_pair
from onyx.db.index_attempt import (
    create_index_attempt_error,
    get_index_attempt,
    get_recent_completed_attempts_for_cc_pair,
    mark_attempt_canceled,
    mark_attempt_failed,
    resolve_index_attempt_errors_for_documents__no_commit,
    transition_attempt_to_in_progress,
)
from onyx.db.index_attempt_metrics import (
    IndexAttemptStage,
    StageEventBuffer,
    time_stage,
)
from onyx.db.indexing_coordination import IndexingCoordination
from onyx.db.models import (
    Connector,
    ConnectorCredentialPair,
    Credential,
    IndexAttempt,
    SearchSettings,
)
from onyx.db.new_parent_backfill import mark_hierarchy_nodes_linked__no_commit
from onyx.db.port_attempt import reindex_finalizing
from onyx.db.search_settings import get_search_settings_by_id
from onyx.file_store.document_batch_storage import (
    DocumentBatchStorage,
    get_document_batch_storage,
    get_stub_batch_storage,
)
from onyx.file_store.staging import (
    RawFileCallback,
    build_raw_file_callback,
    reap_prior_attempt_staged_files,
)
from onyx.indexing.document_write_lock import document_write_lock
from onyx.indexing.indexing_heartbeat import IndexingHeartbeatInterface
from onyx.redis.redis_docprocessing import RedisDocprocessing
from onyx.redis.redis_hierarchy import (
    HierarchyNodeCacheEntry,
    cache_hierarchy_nodes_batch,
    ensure_source_node_exists,
    get_source_node_id_from_cache,
    resolve_parent_node_ids,
)
from onyx.redis.redis_pool import get_redis_client
from onyx.redis.tenant_redis_client import TenantRedisClient
from onyx.utils.fleet_telemetry import emit_corpus_count, emit_stage_counter
from onyx.utils.logger import setup_logger
from onyx.utils.postgres_sanitization import (
    sanitize_document_for_postgres,
    sanitize_hierarchy_nodes_for_postgres,
)
from onyx.utils.variable_functionality import (
    fetch_ee_implementation_or_noop,
    global_version,
)
from shared_configs.configs import MULTI_TENANT
from shared_configs.contextvars import (
    INDEX_ATTEMPT_INFO_CONTEXTVAR,
    get_current_tenant_id,
)

logger = setup_logger(propagate=False)

_FINALIZING_RECHECK_INTERVAL_S = 60

INDEXING_TRACER_NUM_PRINT_ENTRIES = 5


def select_docprocessing_priority(
    db_session: Session,
    *,
    is_primary: bool,
    has_successful_attempt: bool,
    search_settings: SearchSettings | None,
) -> OnyxCeleryPriority:
    """First-time indexing goes before refreshes of indexed connectors. While a
    port-flow reindex finalizes, FUTURE batches go first: the swap waits on
    them."""
    if not has_successful_attempt or (
        not is_primary and reindex_finalizing(db_session, search_settings)
    ):
        return OnyxCeleryPriority.HIGH
    return OnyxCeleryPriority.MEDIUM


def _get_run_config(attempt: IndexAttempt) -> dict[str, Any]:
    """The connector config the attempt runs with: its override, else the
    connector's saved config."""
    if attempt.connector_config_override is not None:
        return attempt.connector_config_override
    return attempt.connector_credential_pair.connector.connector_specific_config


def _get_backfill_window(attempt: IndexAttempt) -> tuple[datetime, datetime]:
    if attempt.poll_range_start is None or attempt.poll_range_end is None:
        raise RuntimeError(f"Backfill attempt {attempt.id} has no window")
    return attempt.poll_range_start, attempt.poll_range_end


def _get_incremental_window_start(
    db_session: Session,
    index_attempt: IndexAttempt,
    search_settings: SearchSettings,
    earliest_index_time: float,
    *,
    full_window: bool = False,
) -> datetime:
    """``full_window``: start from the indexing start whatever the last
    success, as a from-beginning attempt does."""
    # A port-flow FUTURE's resume cursor comes from its synthetic seed
    # (get_last_successful_... keeps ignore_synthetic_seed=False by default).
    last_successful_index_poll_range_end = (
        earliest_index_time
        if index_attempt.from_beginning or full_window
        else get_last_successful_attempt_poll_range_end(
            cc_pair_id=index_attempt.connector_credential_pair_id,
            earliest_index=earliest_index_time,
            search_settings=search_settings,
            db_session=db_session,
        )
    )

    if last_successful_index_poll_range_end > POLL_CONNECTOR_OFFSET:
        return datetime.fromtimestamp(
            last_successful_index_poll_range_end, tz=timezone.utc
        ) - timedelta(minutes=POLL_CONNECTOR_OFFSET)
    # don't go into "negative" time if we've never indexed before
    return datetime.fromtimestamp(0, tz=timezone.utc)


def _new_parent_backfill(
    source: DocumentSource,
    attempt: IndexAttempt,
    window_start: datetime,
    window_end: datetime,
    update_window_start: datetime,
    earliest_index_time: float,
) -> NewParentBackfill | None:
    """The backfill to queue for a parent that this attempt links to the pair
    for the first time. ``update_window_start`` is the time from which the
    pair's update runs read that parent: the window start of an update run,
    or the start of the next one for an edit's backfill.

    None when the attempt reads only parents that are linked (a backfill of
    new parents), when its window goes from the indexing start to that time,
    or when the source asks for none. An edit's backfill over a part of the
    history (an earlier indexing start) reads a new parent only over that
    part, and the update runs after it find the link and ask for nothing."""
    if attempt.backfill_parent_raw_node_ids is not None:
        return None
    if (
        window_start.timestamp() <= earliest_index_time
        and window_end >= update_window_start
    ):
        return None
    return source_new_parent_backfill(source, covered_from=update_window_start)


def new_parent_backfill_for_attempt(
    db_session: Session, attempt: IndexAttempt
) -> NewParentBackfill | None:
    """``_new_parent_backfill`` for an attempt that has its window."""
    connector = attempt.connector_credential_pair.connector
    if source_new_parent_backfill(connector.source, covered_from=None) is None:
        return None
    if attempt.poll_range_start is None or attempt.poll_range_end is None:
        raise RuntimeError(f"Bug: index attempt {attempt.id} has no window.")
    earliest_index_time = (
        connector.indexing_start.timestamp() if connector.indexing_start else 0
    )
    update_window_start = attempt.poll_range_start
    if attempt.is_backfill:
        if attempt.search_settings is None:
            raise RuntimeError(f"Bug: index attempt {attempt.id} has no settings.")
        update_window_start = _get_incremental_window_start(
            db_session, attempt, attempt.search_settings, earliest_index_time
        )
    return _new_parent_backfill(
        connector.source,
        attempt,
        attempt.poll_range_start,
        attempt.poll_range_end,
        update_window_start,
        earliest_index_time,
    )


def _build_start_checkpoint(
    connector: BaseConnector[CT], backfill_parent_raw_node_ids: list[str] | None
) -> CT:
    """The checkpoint of a run that resumes nothing. A backfill of new
    parents starts from a checkpoint that is limited to them."""
    if backfill_parent_raw_node_ids is None:
        return connector.build_dummy_checkpoint()
    if not isinstance(connector, NewParentBackfillConnector):
        raise RuntimeError(
            f"Bug: {type(connector).__name__} cannot run a backfill of new parents."
        )
    # isinstance narrows the class and loses the checkpoint type.
    backfill_connector = cast(NewParentBackfillConnector[CT], connector)
    return backfill_connector.build_parent_backfill_checkpoint(
        backfill_parent_raw_node_ids
    )


def credential_error_in(
    error: BaseException,
) -> CredentialExpiredError | CredentialInvalidError | None:
    """The credential error that ``error`` is, or that it wraps (``raise ...
    from``, or raised while handling it). None when there is none, or when
    the chain shows a token refresh that did not complete
    (TokenRefreshPendingError): the source refused nothing then."""
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, TokenRefreshPendingError):
            return None
        if isinstance(current, (CredentialExpiredError, CredentialInvalidError)):
            return current
        if current.__cause__ is not None:
            current = current.__cause__
        elif current.__suppress_context__:
            current = None
        else:
            current = current.__context__
    return None


def _report_rejected_token(error: Exception, connection_id: int | None) -> None:
    """A personal index pair's source refused the user's token. The
    connection shows Reconnect when a refresh cannot fix it."""
    credential_error = credential_error_in(error)
    rejected = (
        rejected_token_kind(credential_error) if credential_error is not None else None
    )
    if rejected is not None and connection_id is not None:
        report_rejected_token(
            get_current_tenant_id(), rejected, connection_id=connection_id
        )


def _set_user_pair_invalid(cc_pair_id: int) -> None:
    """The source refused the token of a personal index USER pair during the
    fetch: the pair stops as INVALID until a new sign-in, as for a refusal
    at validation. Only an ACTIVE pair changes, so an admin pause stays."""
    with get_session_with_current_tenant() as db_session:
        cc_pair = get_connector_credential_pair_from_id(
            db_session=db_session, cc_pair_id=cc_pair_id
        )
        if (
            cc_pair is not None
            and cc_pair.role == CCPairRole.USER
            and cc_pair.status == ConnectorCredentialPairStatus.ACTIVE
        ):
            update_connector_credential_pair(
                db_session=db_session,
                connector_id=cc_pair.connector_id,
                credential_id=cc_pair.credential_id,
                status=ConnectorCredentialPairStatus.INVALID,
            )


def _get_connector_runner(
    db_session: Session,
    attempt: IndexAttempt,
    batch_size: int,
    start_time: datetime,
    end_time: datetime,
    include_permissions: bool,
    leave_connector_active: bool = LEAVE_CONNECTOR_ACTIVE_ON_INITIALIZATION_FAILURE,
    raw_file_callback: RawFileCallback | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> ConnectorRunner:
    """
    NOTE: `start_time` and `end_time` are only used for poll and checkpointed
    connectors. A load-state connector ignores them and fetches everything,
    so a backfill of such a source is a full run.

    Returns an iterator of document batches and whether the returned documents
    are the complete list of existing documents of the connector. If the task of
    type LOAD_STATE, the list will be considered complete and otherwise
    incomplete.
    """

    task = attempt.connector_credential_pair.connector.input_type

    credential_id = attempt.connector_credential_pair.credential.id
    connector_id = attempt.connector_credential_pair.connector.id
    source = attempt.connector_credential_pair.connector.source
    connector_specific_config = _get_run_config(attempt)
    has_config_override = attempt.connector_config_override is not None
    is_backfill = attempt.is_backfill

    def _record_outcome(error: Exception | None, perm_sync_validated: bool) -> None:
        # Best-effort scribe for the validation outcome below; never raises.
        # INTEGRATION_TESTS_MODE skips the validation itself, so there is no
        # outcome to record. The pair's report describes its saved config, so
        # a run with an override records nothing.
        if INTEGRATION_TESTS_MODE or has_config_override:
            return
        record_blocking_validation_outcome(
            credential_id=credential_id,
            connector_id=connector_id,
            source=source,
            trigger=CapabilityCheckTrigger.INDEXING_ATTEMPT,
            error=error,
            perm_sync_validated=perm_sync_validated,
            connector_specific_config=connector_specific_config,
        )

    try:
        with time_stage(IndexAttemptStage.CONNECTOR_VALIDATION, attempt.id):
            runnable_connector = instantiate_connector(
                db_session=db_session,
                source=attempt.connector_credential_pair.connector.source,
                input_type=task,
                connector_specific_config=connector_specific_config,
                credential=attempt.connector_credential_pair.credential,
                raw_file_callback=raw_file_callback,
                should_stop=should_stop,
                cc_pair_id=attempt.connector_credential_pair.id,
            )

            # The drain needs the pair and the attempt, which are the run's,
            # not stored config, so the factory cannot supply them.
            if isinstance(runnable_connector, EventInboxConnector):
                runnable_connector.set_event_context(
                    cc_pair_id=attempt.connector_credential_pair_id,
                    index_attempt_id=attempt.id,
                )

            if not INTEGRATION_TESTS_MODE:
                runnable_connector.validate_connector_settings()

        perm_sync_validated = (
            not INTEGRATION_TESTS_MODE
            and attempt.connector_credential_pair.access_type.is_perm_synced()
        )
        if perm_sync_validated:
            with time_stage(IndexAttemptStage.PERMISSION_VALIDATION, attempt.id):
                runnable_connector.validate_perm_sync()

        _record_outcome(None, perm_sync_validated=perm_sync_validated)

    except UnexpectedValidationError as e:
        logger.exception(
            "Unable to instantiate connector due to an unexpected temporary issue."
        )
        _record_outcome(e, perm_sync_validated=False)
        raise e
    except ConnectorStopSignal:
        # The attempt stopped while it waited for the source's API budget. The
        # connector is fine, so the pair stays active.
        raise
    except Exception as e:
        logger.exception("Unable to instantiate connector. Pausing until fixed.")
        _record_outcome(e, perm_sync_validated=False)
        _report_rejected_token(
            e, attempt.connector_credential_pair.credential.integration_connection_id
        )
        # since we failed to even instantiate the connector, we pause the CCPair since
        # it will never succeed

        # Sometimes there are cases where the connector will
        # intermittently fail to initialize in which case we should pass in
        # leave_connector_active=True to allow it to continue.
        # For example, if there is nightly maintenance on a Confluence Server instance,
        # the connector will fail to initialize every night.
        # A backfill may run a partial config, so its failure never pauses the pair.
        # Validation can wait on the source for minutes, and a database or proxy
        # can drop a connection that waits that long, so the pause uses a new
        # session.
        # A credential error on a personal index USER pair sets it INVALID,
        # not PAUSED: only the system sets INVALID, so a new sign-in can set
        # it back to ACTIVE (ee/onyx/personal_index/connect.py) and an admin
        # pause stays. The member sees Reconnect. A refresh that did not
        # complete is not a refusal by the source: the pair stays active.
        pause_status: ConnectorCredentialPairStatus | None = (
            ConnectorCredentialPairStatus.PAUSED
        )
        if attempt.connector_credential_pair.role == CCPairRole.USER:
            if credential_error_in(e) is not None:
                pause_status = ConnectorCredentialPairStatus.INVALID
            elif isinstance(e, TokenRefreshPendingError):
                pause_status = None
        elif attempt.connector_credential_pair.role == CCPairRole.CONTENT:
            # A content pair that fails its check is INVALID, not PAUSED: the
            # template's pairs then grant nothing
            # (personal_index_granting_clause), and an admin's own pause
            # keeps the grants. Resume sets it ACTIVE, and the next index
            # attempt validates again.
            pause_status = ConnectorCredentialPairStatus.INVALID
        if not leave_connector_active and not is_backfill and pause_status is not None:
            with get_session_with_current_tenant() as pause_session:
                cc_pair = get_connector_credential_pair_from_id(
                    db_session=pause_session,
                    cc_pair_id=attempt.connector_credential_pair.id,
                )
                if cc_pair and cc_pair.status == ConnectorCredentialPairStatus.ACTIVE:
                    update_connector_credential_pair(
                        db_session=pause_session,
                        connector_id=attempt.connector_credential_pair.connector.id,
                        credential_id=attempt.connector_credential_pair.credential.id,
                        status=pause_status,
                    )
        raise e

    return ConnectorRunner(
        connector=runnable_connector,
        batch_size=batch_size,
        include_permissions=include_permissions,
        time_range=(start_time, end_time),
    )


_TimedYield = TypeVar("_TimedYield")

# Connectors can produce hundreds of batches per run; flushing the
# CONNECTOR_FETCH buffer every N events keeps the DB-write rate bounded
# while still surfacing per-run aggregates with low latency.
_CONNECTOR_FETCH_FLUSH_EVERY = 8


def _emit_fetch_telemetry(
    index_attempt_id: int, item: object, duration_ms: int
) -> None:
    """Count the documents and the failure of one ConnectorRunner batch."""
    if isinstance(item, tuple) and len(item) == 4:
        docs, hierarchy, failure, _checkpoint = item
        if docs is None and hierarchy is None and failure is None:
            return
        emit_stage_counter(
            index_attempt_id,
            "fetch",
            {
                "fetch_docs": len(docs) if isinstance(docs, list) else 0,
                "fetch_errors": int(failure is not None),
            },
            duration_ms=duration_ms,
        )


def _is_fetch_batch(item: object) -> bool:
    if not (isinstance(item, tuple) and len(item) == 4):
        return False
    docs, hierarchy, _failure, _checkpoint = item
    return bool(docs) or bool(hierarchy)


def _timed_connector_runs(
    runner_iterable: Iterable[_TimedYield],
    index_attempt_id: int,
) -> Generator[_TimedYield, None, None]:
    """Yield from `runner_iterable`, recording one CONNECTOR_FETCH event per
    document or hierarchy batch with the time spent inside the connector
    waiting for it.

    Failure and checkpoint-only yields are not batches: their wait time is
    carried into the next batch, and time after the last batch is dropped.
    Time is measured between consecutive ``next()`` calls so the metric
    reflects "how slow is the source itself" rather than "how slow is each
    iteration of the docfetching loop body".

    Events are accumulated in a ``StageEventBuffer`` and flushed in small
    batches (and once on terminal exit, including when the connector
    raises) so we don't pay one DB round-trip per yielded batch.
    """
    buffer = StageEventBuffer(IndexAttemptStage.CONNECTOR_FETCH, index_attempt_id)
    runner_iter = iter(runner_iterable)
    carried_ms = 0
    try:
        while True:
            fetch_start = time.monotonic()
            try:
                item = next(runner_iter)
            except StopIteration:
                return
            except Exception:
                # Record the partial duration of the failing fetch so the
                # terminal error iteration isn't lost from the metric.
                failed_ms: int = carried_ms + max(
                    0, int((time.monotonic() - fetch_start) * 1000)
                )
                buffer.record(failed_ms)
                emit_stage_counter(
                    index_attempt_id,
                    "fetch",
                    {"fetch_errors": 1},
                    duration_ms=failed_ms,
                )
                raise
            carried_ms += max(0, int((time.monotonic() - fetch_start) * 1000))
            if not _is_fetch_batch(item):
                _emit_fetch_telemetry(index_attempt_id, item, 0)
                yield item
                continue
            buffer.record(carried_ms)
            _emit_fetch_telemetry(index_attempt_id, item, carried_ms)
            carried_ms = 0
            if buffer.count >= _CONNECTOR_FETCH_FLUSH_EVERY:
                buffer.flush()
            yield item
    finally:
        buffer.flush()


def connector_uses_conversion_stage(connector: BaseConnector) -> bool:
    """True when docfetching lists this connector's documents as stubs and the
    conversion stage fetches them. The connector must list with a checkpoint
    and convert from its own listing payload."""
    return (
        isinstance(connector, CheckpointedSlimConnector)
        and isinstance(connector, Resolver)
        and connector.listing_payload_type is not None
    )


def pair_uses_match_any_gate(cc_pair: ConnectorCredentialPair) -> bool:
    """A personal index user pair also skips a document that another pair
    indexed at the listed version, and adds its own row for it. The user's
    access then comes from the row, with no download and no embedding."""
    return cc_pair.role == CCPairRole.USER


def drop_unchanged_stubs(
    stubs: list[SlimDocumentStub],
    connector_id: int,
    credential_id: int,
    *,
    cc_pair_id: int,
    index_attempt_id: int,
    match_any_pair: bool = False,
) -> list[SlimDocumentStub]:
    """Drops the stubs whose document is in the index with the same modified
    time and size, so the conversion stage does not fetch it again. A stub
    with no modified time is kept. With `match_any_pair`, a document that
    another pair indexed at that version is dropped too, this pair's row for
    it is added, and the pair's open errors for it close (``index_attempt_id``
    resolves them), as when docprocessing indexes it."""
    listed = {
        stub.id: (stub.doc_updated_at, stub.size_bytes)
        for stub in stubs
        if stub.doc_updated_at is not None
    }
    with get_session_with_current_tenant() as db_session:
        unchanged = get_unchanged_document_ids(
            db_session, connector_id, credential_id, listed
        )
    if match_any_pair:
        unchanged |= _add_rows_under_document_locks(
            [doc_id for doc_id in listed if doc_id not in unchanged],
            lambda db_session, document_ids: get_unchanged_document_ids(
                db_session,
                connector_id,
                credential_id,
                {doc_id: listed[doc_id] for doc_id in document_ids},
                match_any_pair=True,
            ),
            connector_id,
            credential_id,
            cc_pair_id=cc_pair_id,
            index_attempt_id=index_attempt_id,
            busy_message="downloading the listed documents that another pair indexed",
        )
    # A batch can list one id twice (a Drive run past its dedup cap); only
    # the stub whose version matched is dropped.
    return [
        stub
        for stub in stubs
        if stub.id not in unchanged
        or (stub.doc_updated_at, stub.size_bytes) != listed[stub.id]
    ]


def add_rows_for_listed_documents(
    stubs: list[SlimDocumentStub],
    connector_id: int,
    credential_id: int,
    *,
    cc_pair_id: int,
    index_attempt_id: int,
) -> set[str]:
    """Listing-only user pair (personal index, stack B): adds this pair's row
    for each listed document that the template's content pair indexed, and
    returns their ids. The caller stores no stub, so nothing is downloaded: a
    document the content pair has not indexed yet gets its row at a later
    listing, as does every document when the locks are busy."""
    return _add_rows_under_document_locks(
        [stub.id for stub in stubs],
        lambda db_session, document_ids: get_content_indexed_document_ids(
            db_session, connector_id, credential_id, document_ids
        ),
        connector_id,
        credential_id,
        cc_pair_id=cc_pair_id,
        index_attempt_id=index_attempt_id,
        busy_message="the next listing adds the listed documents",
    )


def _add_rows_under_document_locks(
    document_ids: list[str],
    match: Callable[[Session, Collection[str]], set[str]],
    connector_id: int,
    credential_id: int,
    *,
    cc_pair_id: int,
    index_attempt_id: int,
    busy_message: str,
) -> set[str]:
    """Adds this pair's row for each document that ``match`` returns, closes
    the pair's open errors for them (as when docprocessing indexes them), and
    returns their ids.

    The write locks keep a cleanup task of another pair from deleting a
    document between its plan and its delete, which would also delete the new
    row. Under the locks the match runs again, so a document deleted or
    changed meanwhile gets no row. When the locks are busy, no row is added."""
    with get_session_with_current_tenant() as db_session:
        candidates = match(db_session, document_ids)
    if not candidates:
        return set()
    try:
        with document_write_lock(get_current_tenant_id(), candidates) as confirm_held:
            with get_session_with_current_tenant() as db_session:
                matched = match(db_session, candidates)
                new_row_ids = add_pair_rows_for_unchanged__no_commit(
                    db_session, connector_id, credential_id, matched
                )
                resolve_index_attempt_errors_for_documents__no_commit(
                    db_session, cc_pair_id, matched, index_attempt_id
                )
                confirm_held()
                db_session.commit()
                # Personal index: see forget_revoked_answers_for_new_rows.
                fetch_ee_implementation_or_noop(
                    "onyx.personal_index.revocation",
                    "forget_revoked_answers_for_new_rows",
                )(db_session, connector_id, credential_id, new_row_ids)
    except (CacheLockAcquisitionError, CacheLockLostError):
        logger.warning(
            "Document write locks busy; %s: count=%s connector=%s credential=%s",
            busy_message,
            len(candidates),
            connector_id,
            credential_id,
        )
        return set()
    return matched


_ListerYield = tuple[
    list[SlimDocumentStub] | None,
    list[HierarchyNode] | None,
    ConnectorFailure | None,
    ConnectorCheckpoint | None,
]


def list_stub_batches(
    connector: CheckpointedSlimConnector,
    checkpoint: ConnectorCheckpoint,
    start: datetime,
    end: datetime,
    batch_size: int,
    *,
    include_permissions: bool,
) -> Generator[_ListerYield, None, None]:
    """One call of the connector's slim listing, in the shape of
    ``ConnectorRunner.run``: stub batches, hierarchy node batches and failures,
    then the next checkpoint. A hierarchy batch goes out before the stub batch
    that follows it, so a parent is stored before its documents.

    ``include_permissions`` is the choice the attempt makes for fetching: the
    hierarchy nodes then carry their permissions, as on the fetching path.
    The conversion reads the documents' permissions.

    A plain ``SlimDocument`` is a document that the indexing filters drop. The
    listing yields it for pruning, and indexing does not use it."""
    listing = connector.retrieve_slim_docs_from_checkpoint(
        start=start.timestamp(),
        end=end.timestamp(),
        checkpoint=checkpoint,
        include_permissions=include_permissions,
    )
    stubs: list[SlimDocumentStub] = []
    nodes: list[HierarchyNode] = []
    while True:
        try:
            item = next(listing)
        except StopIteration as stop:
            next_checkpoint: ConnectorCheckpoint = stop.value
            break
        if isinstance(item, ConnectorFailure):
            yield None, None, item, None
        elif isinstance(item, HierarchyNode):
            nodes.append(item)
            if len(nodes) >= batch_size:
                yield None, nodes, None, None
                nodes = []
        elif isinstance(item, SlimDocumentStub):
            stubs.append(item)
            if len(stubs) >= batch_size:
                if nodes:
                    yield None, nodes, None, None
                    nodes = []
                yield stubs, None, None, None
                stubs = []
    if nodes:
        yield None, nodes, None, None
    if stubs:
        yield stubs, None, None, None
    yield None, None, None, next_checkpoint


def strip_null_characters(doc_batch: list[Document]) -> list[Document]:
    cleaned_batch = []
    for doc in doc_batch:
        if sys.getsizeof(doc) > MAX_FILE_SIZE_BYTES:
            logger.warning(
                "doc %s too large, Document size: %s", doc.id, sys.getsizeof(doc)
            )
        cleaned_batch.append(sanitize_document_for_postgres(doc))

    return cleaned_batch


def _check_connector_and_attempt_status(
    db_session_temp: Session,
    cc_pair_id: int,
    search_settings_status: IndexModelStatus,
    index_attempt_id: int,
) -> None:
    """
    Checks the status of the connector credential pair and index attempt.
    Raises a RuntimeError if any conditions are not met.
    """
    cc_pair_loop = get_connector_credential_pair_from_id(
        db_session_temp,
        cc_pair_id,
    )
    if not cc_pair_loop:
        raise RuntimeError(f"CC pair {cc_pair_id} not found in DB.")

    if (
        cc_pair_loop.status == ConnectorCredentialPairStatus.PAUSED
        and search_settings_status != IndexModelStatus.FUTURE
    ) or cc_pair_loop.status == ConnectorCredentialPairStatus.DELETING:
        raise ConnectorStopSignal(f"Connector {cc_pair_loop.status.value.lower()}")

    index_attempt_loop = get_index_attempt(db_session_temp, index_attempt_id)
    if not index_attempt_loop:
        raise RuntimeError(f"Index attempt {index_attempt_id} not found in DB.")

    if index_attempt_loop.status == IndexingStatus.CANCELED:
        raise ConnectorStopSignal(f"Index attempt {index_attempt_id} was canceled")

    if index_attempt_loop.status != IndexingStatus.IN_PROGRESS:
        error_str = ""
        if index_attempt_loop.error_msg:
            error_str = f" Original error: {index_attempt_loop.error_msg}"

        raise RuntimeError(
            f"Index Attempt is not running, status is {index_attempt_loop.status}.{error_str}"
        )

    if index_attempt_loop.celery_task_id is None:
        raise RuntimeError(f"Index attempt {index_attempt_id} has no celery task id")


# TODO: delete from here if ends up unused
def _check_failure_threshold(
    total_failures: int,
    document_count: int,
    batch_num: int,
    last_failure: ConnectorFailure | None,
) -> None:
    """Check if we've hit the failure threshold and raise an appropriate exception if so.

    We consider the threshold hit if:
    1. We have more than 3 failures AND
    2. Failures account for more than 10% of processed documents
    """
    # Persistent indexing: never abort on failure volume.
    if PERSISTENT_INDEXING:
        return

    failure_ratio = total_failures / (document_count or 1)

    FAILURE_THRESHOLD = 3
    FAILURE_RATIO_THRESHOLD = 0.1
    if total_failures > FAILURE_THRESHOLD and failure_ratio > FAILURE_RATIO_THRESHOLD:
        logger.error(
            "Connector run failed with '%s' errors after '%s' batches.",
            total_failures,
            batch_num,
        )
        if last_failure and last_failure.exception:
            raise last_failure.exception from last_failure.exception

        raise RuntimeError(
            f"Connector run encountered too many errors, aborting. Last error: {last_failure}"
        )


def mark_attempt_failed_unless_terminal(
    index_attempt_id: int, error: Exception
) -> None:
    """Fail the attempt with ``error`` unless it is already terminal. The
    watchdog's reason names only the exit code, so the real message is recorded
    here. Best effort: the watchdog still fails the attempt if this write misses."""
    try:
        with get_session_with_current_tenant() as db_session:
            mark_attempt_failed(
                index_attempt_id,
                db_session,
                failure_reason=str(error) or type(error).__name__,
                full_exception_trace="".join(traceback.format_exception(error)),
                unless_terminal=True,
            )
    except Exception:
        logger.exception("Failed to mark attempt %s as failed", index_attempt_id)


def run_docfetching_entrypoint(
    app: Celery,
    index_attempt_id: int,
    tenant_id: str,
    connector_credential_pair_id: int,
    is_ee: bool = False,
    callback: IndexingHeartbeatInterface | None = None,
) -> None:
    """Don't swallow exceptions here ... propagate them up."""

    if is_ee:
        global_version.set_ee()

    # set the indexing attempt ID so that all log messages from this process
    # will have it added as a prefix
    token = INDEX_ATTEMPT_INFO_CONTEXTVAR.set(
        (connector_credential_pair_id, index_attempt_id)
    )
    with get_session_with_current_tenant() as db_session:
        attempt = transition_attempt_to_in_progress(index_attempt_id, db_session)

        tenant_str = ""
        if MULTI_TENANT:
            tenant_str = f" for tenant {tenant_id}"

        connector_name = attempt.connector_credential_pair.connector.name
        connector_config = _get_run_config(attempt)
        credential_id = attempt.connector_credential_pair.credential_id

    logger.info(
        "Docfetching starting%s: connector='%s' config='%s' credentials='%s'",
        tenant_str,
        connector_name,
        connector_config,
        credential_id,
    )

    raw_file_callback = build_raw_file_callback(
        index_attempt_id=index_attempt_id,
        cc_pair_id=connector_credential_pair_id,
        tenant_id=tenant_id,
    )

    connector_document_extraction(
        app,
        index_attempt_id,
        attempt.connector_credential_pair_id,
        attempt.search_settings_id,
        tenant_id,
        callback,
        raw_file_callback=raw_file_callback,
    )

    logger.info(
        "Docfetching finished%s: connector='%s' config='%s' credentials='%s'",
        tenant_str,
        connector_name,
        connector_config,
        credential_id,
    )

    INDEX_ATTEMPT_INFO_CONTEXTVAR.reset(token)


def connector_document_extraction(
    app: Celery,
    index_attempt_id: int,
    cc_pair_id: int,
    search_settings_id: int,
    tenant_id: str,
    callback: IndexingHeartbeatInterface | None = None,
    raw_file_callback: RawFileCallback | None = None,
) -> None:
    """Extract documents from connector and queue them for indexing pipeline processing.

    This is the first part of the split indexing process that runs the connector
    and extracts documents, storing them in the filestore for later processing.
    """

    start_time = time.monotonic()

    logger.info(
        "Document extraction starting: attempt=%s cc_pair=%s search_settings=%s tenant=%s",
        index_attempt_id,
        cc_pair_id,
        search_settings_id,
        tenant_id,
    )

    # Initialize memory tracer. NOTE: won't actually do anything if
    # `INDEXING_TRACER_INTERVAL` is 0.
    memory_tracer = MemoryTracer(interval=INDEXING_TRACER_INTERVAL)
    memory_tracer.start()

    index_attempt = None
    last_batch_num = 0  # used to continue from checkpointing
    with get_session_with_current_tenant() as db_session:
        index_attempt = get_index_attempt(
            db_session,
            index_attempt_id,
            eager_load_cc_pair=True,
            eager_load_search_settings=True,
        )
        if not index_attempt:
            raise RuntimeError(f"Index attempt {index_attempt_id} not found")

        if index_attempt.search_settings is None:
            raise ValueError("Search settings must be set for indexing")

        # Read once: the batch tasks get it so they need no lookup per batch.
        is_backfill = index_attempt.is_backfill
        batch_storage = get_document_batch_storage(
            cc_pair_id, index_attempt_id, is_backfill=is_backfill
        )

        # Clear the indexing trigger this attempt serves, to prevent duplicate
        # indexing attempts. A backfill serves none, a FUTURE attempt serves none
        # (the trigger is for the current index), and a REINDEX trigger is served
        # only by a run from the beginning: a full run held back during a reindex
        # keeps its trigger until that run.
        trigger = index_attempt.connector_credential_pair.indexing_trigger
        serves_trigger = trigger == IndexingMode.UPDATE or (
            trigger == IndexingMode.REINDEX and index_attempt.from_beginning
        )
        if (
            serves_trigger
            and not index_attempt.is_backfill
            and index_attempt.search_settings.status == IndexModelStatus.PRESENT
        ):
            logger.info(
                "Clearing indexing trigger: cc_pair=%s trigger=%s",
                index_attempt.connector_credential_pair.id,
                index_attempt.connector_credential_pair.indexing_trigger,
            )
            mark_ccpair_with_indexing_trigger(
                index_attempt.connector_credential_pair.id, None, db_session
            )

        db_connector = index_attempt.connector_credential_pair.connector
        db_credential = index_attempt.connector_credential_pair.credential
        is_primary = index_attempt.search_settings.status == IndexModelStatus.PRESENT
        is_connector_public = (
            index_attempt.connector_credential_pair.access_type == AccessType.PUBLIC
        )
        hierarchy_claim_only = (
            index_attempt.connector_credential_pair.role == CCPairRole.USER
        )

        from_beginning = index_attempt.from_beginning
        # A personal index user pair on a template with a content pair only
        # lists document IDs, with the user's token, and never downloads.
        lists_only = (
            listing_only_content_pair(
                db_session, index_attempt.connector_credential_pair
            )
            is not None
        )
        has_successful_attempt = (
            index_attempt.connector_credential_pair.last_successful_index_time
            is not None
        )
        docprocessing_priority = select_docprocessing_priority(
            db_session,
            is_primary=is_primary,
            has_successful_attempt=has_successful_attempt,
            search_settings=index_attempt.search_settings,
        )
        # A FUTURE attempt that started before the last port finished re-checks
        # while it runs, so its later batches get the finalizing boost too.
        recheck_finalizing = (
            not is_primary and docprocessing_priority != OnyxCeleryPriority.HIGH
        )
        last_finalizing_check = time.monotonic()

        earliest_index_time = (
            db_connector.indexing_start.timestamp()
            if db_connector.indexing_start
            else 0
        )
        should_fetch_permissions_during_indexing = (
            index_attempt.connector_credential_pair.access_type.is_perm_synced()
            and source_should_fetch_permissions_during_indexing(db_connector.source)
            # if we've already successfully indexed, let the doc_sync job take care
            # of doc-level permissions. Zoom skips both halves: with no doc_sync to
            # fall back on, anything indexing misses -- including a document the
            # secondary crawl creates before the primary sees it -- is missed for good.
            and (
                db_connector.source == DocumentSource.ZOOM
                or source_fetches_permissions_on_every_index(db_connector.source)
                or (is_primary and (from_beginning or not has_successful_attempt))
            )
        )

        # A backfill resumes nothing. The query skips backfills, so a normal
        # attempt never resumes a backfill's window or checkpoint either.
        most_recent_attempt = (
            None
            if index_attempt.is_backfill
            else next(
                iter(
                    get_recent_completed_attempts_for_cc_pair(
                        cc_pair_id=cc_pair_id,
                        search_settings_id=index_attempt.search_settings_id,
                        db_session=db_session,
                        limit=1,
                    )
                ),
                None,
            )
        )

        # The hash of the config this run uses. It replaces the hash stamped at
        # creation, because the config can change before the attempt starts.
        connector_config_hash = compute_connector_config_hash(
            _get_run_config(index_attempt)
        )
        config_changed_since_last_attempt = (
            most_recent_attempt is not None
            and attempt_config_differs(most_recent_attempt, connector_config_hash)
        )
        if config_changed_since_last_attempt:
            logger.info(
                "Connector config changed since the last attempt; starting a fresh window and checkpoint: cc_pair=%s",
                cc_pair_id,
            )

        if index_attempt.is_backfill:
            window_start, window_end = _get_backfill_window(index_attempt)
        else:
            window_start = _get_incremental_window_start(
                db_session,
                index_attempt,
                index_attempt.search_settings,
                earliest_index_time,
                # A new share does not change a file's modified time, so an
                # incremental listing never sees the user's new grants. The
                # source cannot tell a listing-only run from a user pair that
                # downloads (same token mode), so the framework decides.
                full_window=lists_only,
            )
            # if the last attempt didn't complete cleanly, reuse the same window. This
            # is necessary to ensure correctness with checkpointing. If we don't do this,
            # things like new slack channels could be missed (since existing slack
            # channels are cached as part of the checkpoint).
            if (
                most_recent_attempt
                and most_recent_attempt.poll_range_end
                and most_recent_attempt.status.should_reuse_checkpoint()
                and not config_changed_since_last_attempt
            ):
                window_end = most_recent_attempt.poll_range_end
            else:
                window_end = datetime.now(tz=timezone.utc)

        # The pipeline skips a document that did not change, so a full run
        # does not rewrite its access. Metadata sync does. A run for a new
        # index writes every document, access included. Perm-synced pairs are
        # marked too: prepare commits a new external ACL before the index
        # write, so a failed write leaves an index ACL that no gate sees.
        if from_beginning and is_primary:
            mark_cc_pair_documents_for_sync__no_commit(db_session, [cc_pair_id])

        index_attempt.poll_range_start = window_start
        index_attempt.poll_range_end = window_end
        index_attempt.connector_config_hash = connector_config_hash
        db_session.commit()

        new_parent_backfill = new_parent_backfill_for_attempt(db_session, index_attempt)
        backfill_parent_raw_node_ids = index_attempt.backfill_parent_raw_node_ids

        try:
            connector_runner = _get_connector_runner(
                db_session=db_session,
                attempt=index_attempt,
                batch_size=INDEX_BATCH_SIZE,
                start_time=window_start,
                end_time=window_end,
                include_permissions=should_fetch_permissions_during_indexing,
                raw_file_callback=raw_file_callback,
                should_stop=callback.should_stop if callback is not None else None,
            )
        except ConnectorStopSignal as e:
            logger.info(
                "Marking attempt %s as canceled due to a stop signal during validation.",
                index_attempt_id,
            )
            # A new session: validation can wait long enough for the database
            # or a proxy to drop the setup session's connection.
            with get_session_with_current_tenant() as cancel_session:
                mark_attempt_canceled(index_attempt_id, cancel_session, reason=str(e))
            memory_tracer.stop()
            return

        # don't use a checkpoint if we're explicitly indexing from
        # the beginning in order to avoid weird interactions between
        # checkpointing / failure handling
        # OR
        # if the last attempt was successful
        # OR
        # if the connector config changed since the last attempt
        # OR
        # if this is a backfill, which never resumes. Its batch storage is
        # separate, so the cleanup leaves normal attempts' batches alone.
        # With the conversion stage, docfetching only lists: it stores stub
        # batches and the docconversion worker fetches the documents.
        if lists_only and not connector_can_list_only(connector_runner.connector):
            error = RuntimeError(
                f"{db_connector.source.value} user pairs of a template with a "
                "content pair must list only, and the connector cannot."
            )
            mark_attempt_failed_unless_terminal(index_attempt_id, error)
            memory_tracer.stop()
            raise error
        # A listing-only attempt uses the lister: its stubs only add rows, and
        # no stub batch is stored, so no conversion runs.
        lister_mode = lists_only or connector_uses_conversion_stage(
            connector_runner.connector
        )
        lister_task_id = index_attempt.celery_task_id
        # The lister drops a listed document when the index has that version.
        # A run from the beginning and a run for a new index need every
        # document, so they drop none.
        skip_unchanged_stubs = lister_mode and is_primary and not from_beginning
        match_any_gate = pair_uses_match_any_gate(
            index_attempt.connector_credential_pair
        )
        stub_storage = get_stub_batch_storage(
            cc_pair_id, index_attempt_id, is_backfill=is_backfill
        )
        # The listing and the fetch share one checkpoint model, and a
        # checkpoint of one cannot continue the other.
        stage_changed_since_last_attempt = (
            most_recent_attempt is not None
            and most_recent_attempt.uses_conversion_stage != lister_mode
        )
    # The batch moves and deletes below take one file-store call per batch, so
    # they run with no session open. A connection left idle in a transaction
    # for that long can be dropped by the database or a proxy.
    stub_batches_taken_over = 0
    resuming_from_checkpoint = False
    with time_stage(IndexAttemptStage.CHECKPOINT_LOAD, index_attempt_id):
        if (
            index_attempt.from_beginning
            or index_attempt.is_backfill
            or (most_recent_attempt and most_recent_attempt.status.is_successful())
            or config_changed_since_last_attempt
            or stage_changed_since_last_attempt
        ):
            logger.info(
                "Cleaning up all old batches for index attempt %s before starting new run",
                index_attempt_id,
            )
            batch_storage.cleanup_all_batches()
            checkpoint = _build_start_checkpoint(
                connector_runner.connector, backfill_parent_raw_node_ids
            )
        else:
            logger.info(
                "Getting latest valid checkpoint for index attempt %s",
                index_attempt_id,
            )
            with get_session_with_current_tenant() as db_session:
                checkpoint, resuming_from_checkpoint = get_latest_valid_checkpoint(
                    db_session=db_session,
                    cc_pair_id=cc_pair_id,
                    search_settings_id=index_attempt.search_settings_id,
                    window_start=window_start,
                    window_end=window_end,
                    connector=connector_runner.connector,
                    connector_config_hash=connector_config_hash,
                    uses_conversion_stage=lister_mode,
                )

            if (
                isinstance(connector_runner.connector, CheckpointedConnector)
                and resuming_from_checkpoint
            ) or (
                most_recent_attempt
                and most_recent_attempt.total_batches is not None
                and not checkpoint.has_more
            ):
                last_batch_num = reissue_old_batches(
                    batch_storage,
                    index_attempt_id,
                    cc_pair_id,
                    tenant_id,
                    app,
                    most_recent_attempt.id if most_recent_attempt else None,
                    docprocessing_priority,
                )
                if lister_mode:
                    stub_batches_taken_over = stub_storage.renumber_old_batches(
                        last_batch_num
                    )
            else:
                logger.info(
                    "Cleaning up all batches for index attempt %s before starting new run",
                    index_attempt_id,
                )
                # for non-checkpointed connectors, throw out batches from previous unsuccessful attempts
                # because we'll be getting those documents again anyways.
                batch_storage.cleanup_all_batches()

    # Reap STAGING orphans from prior attempts on this cc_pair before
    # fetching. Catches the crashed-worker case where the previous attempt
    # could not run its own cleanup (OOM kill, pod eviction). It runs after
    # the batches of earlier attempts were taken over, which retags the
    # files they reference to this attempt, so the sweep keeps those. A
    # backfill skips it: its batch storage is separate, so the batches
    # that normal attempts left stay for a later resume, and so must the
    # files they reference. The next normal attempt sweeps for it.
    if not is_backfill:
        reap_prior_attempt_staged_files(
            current_attempt_id=index_attempt_id,
            cc_pair_id=cc_pair_id,
            tenant_id=tenant_id,
        )

    with get_session_with_current_tenant() as db_session:
        save_checkpoint(
            db_session=db_session,
            index_attempt_id=index_attempt_id,
            checkpoint=checkpoint,
        )

        if lister_mode:
            IndexingCoordination.start_stub_batches(
                db_session, index_attempt_id, last_batch_num, stub_batches_taken_over
            )
            last_batch_num += stub_batches_taken_over

    if stub_batches_taken_over:
        _dispatch_stub_batches(
            app,
            index_attempt_id=index_attempt_id,
            cc_pair_id=cc_pair_id,
            tenant_id=tenant_id,
            is_backfill=is_backfill,
            task_id=lister_task_id,
        )

    batch_num = last_batch_num  # starts at 0 if no last batch
    total_doc_batches_queued = 0
    total_failures = 0
    document_count = 0
    backpressure = (
        ListingBackpressure(index_attempt_id, db_connector.source)
        if lister_mode
        else None
    )
    search_settings_status = index_attempt.search_settings.status

    def raise_if_stopped() -> None:
        if callback and callback.should_stop():
            raise ConnectorStopSignal("Connector stop signal detected")
        with get_session_with_current_tenant() as db_session_tmp:
            _check_connector_and_attempt_status(
                db_session_tmp, cc_pair_id, search_settings_status, index_attempt_id
            )

    try:
        # Ensure the SOURCE-type root hierarchy node exists before processing.
        # This is the root of the hierarchy tree for this source - all other
        # hierarchy nodes should ultimately have this as an ancestor.
        redis_client = get_redis_client(tenant_id=tenant_id)
        with get_session_with_current_tenant() as db_session:
            ensure_source_node_exists(redis_client, db_session, db_connector.source)

        # A listing-only run that lists the whole window from its start
        # records what it lists, to remove the rows it did not list.
        listing_record: ListingRecord | None = None
        if lists_only:
            ensure_listing_workspace(connector_runner.connector, db_connector)
            if not resuming_from_checkpoint and not is_backfill:
                listing_record = ListingRecord.start(db_connector.id, db_credential.id)

        while checkpoint.has_more:
            logger.debug(
                "Running '%s' connector with checkpoint: %s",
                db_connector.source.value,
                checkpoint,
            )
            for (
                document_batch,
                stub_batch,
                hierarchy_node_batch,
                failure,
                next_checkpoint,
            ) in _fetch_or_list_runs(
                connector_runner,
                checkpoint,
                window_start,
                window_end,
                index_attempt_id,
                lister_mode,
            ):
                # Check if connector is disabled mid run and stop if so unless it's the secondary
                # index being built. We want to populate it even for paused connectors
                # Often paused connectors are sources that aren't updated frequently but the
                # contents still need to be initially pulled.
                if callback and callback.should_stop():
                    raise ConnectorStopSignal("Connector stop signal detected")

                with get_session_with_current_tenant() as db_session_tmp:
                    _check_connector_and_attempt_status(
                        db_session_tmp,
                        cc_pair_id,
                        index_attempt.search_settings.status,
                        index_attempt_id,
                    )
                    if (
                        recheck_finalizing
                        and time.monotonic() - last_finalizing_check
                        >= _FINALIZING_RECHECK_INTERVAL_S
                    ):
                        last_finalizing_check = time.monotonic()
                        if reindex_finalizing(
                            db_session_tmp,
                            get_search_settings_by_id(
                                db_session_tmp, index_attempt.search_settings_id
                            ),
                        ):
                            docprocessing_priority = OnyxCeleryPriority.HIGH
                            recheck_finalizing = False

                if failure is not None:
                    if failure.exception is not None:
                        with sentry_sdk.new_scope() as scope:
                            scope.set_tag("stage", "connector_fetch")
                            scope.set_tag("connector_source", db_connector.source.value)
                            scope.set_tag("cc_pair_id", str(cc_pair_id))
                            scope.set_tag("index_attempt_id", str(index_attempt_id))
                            scope.set_tag("tenant_id", tenant_id)
                            if failure.failed_document:
                                scope.set_tag(
                                    "doc_id", failure.failed_document.document_id
                                )
                            if failure.failed_entity:
                                scope.set_tag(
                                    "entity_id", failure.failed_entity.entity_id
                                )
                            scope.fingerprint = [
                                "connector-fetch-failure",
                                db_connector.source.value,
                                type(failure.exception).__name__,
                            ]
                            sentry_sdk.capture_exception(failure.exception)
                    total_failures += 1
                    with get_session_with_current_tenant() as db_session:
                        create_index_attempt_error(
                            index_attempt_id,
                            cc_pair_id,
                            failure,
                            db_session,
                        )
                    _check_failure_threshold(
                        total_failures, document_count, batch_num, failure
                    )

                if next_checkpoint:
                    checkpoint = next_checkpoint

                # Process hierarchy nodes batch - upsert to Postgres and cache in Redis
                if hierarchy_node_batch:
                    if listing_record is not None:
                        listing_record.add_nodes(hierarchy_node_batch)
                    with time_stage(
                        IndexAttemptStage.HIERARCHY_UPSERT, index_attempt_id
                    ):
                        len_cleaned = cache_and_upsert_hierarchy_nodes(
                            db_connector,
                            db_credential,
                            is_connector_public,
                            hierarchy_node_batch,
                            new_parent_backfill,
                            claim_only=hierarchy_claim_only,
                        )

                    logger.debug(
                        "Persisted and cached %s hierarchy nodes for attempt=%s",
                        len_cleaned,
                        index_attempt_id,
                    )

                if stub_batch:
                    listed_count = len(stub_batch)
                    # The failure ratio counts every listed document, also
                    # the ones dropped as unchanged.
                    document_count += listed_count
                    if lists_only:
                        if listing_record is not None:
                            listing_record.add_stubs(stub_batch)
                        add_rows_for_listed_documents(
                            stub_batch,
                            db_connector.id,
                            db_credential.id,
                            cc_pair_id=cc_pair_id,
                            index_attempt_id=index_attempt_id,
                        )
                        stub_batch = []
                    elif skip_unchanged_stubs:
                        stub_batch = drop_unchanged_stubs(
                            stub_batch,
                            db_connector.id,
                            db_credential.id,
                            cc_pair_id=cc_pair_id,
                            index_attempt_id=index_attempt_id,
                            match_any_pair=match_any_gate,
                        )
                    with get_session_with_current_tenant() as db_session:
                        IndexingCoordination.record_stubs_listed(
                            db_session,
                            index_attempt_id,
                            listed_count,
                            listed_count - len(stub_batch),
                        )

                if stub_batch:
                    with time_stage(
                        IndexAttemptStage.DOC_BATCH_STORE, index_attempt_id
                    ):
                        stub_storage.store_batch(batch_num, stub_batch)
                        with get_session_with_current_tenant() as db_session:
                            IndexingCoordination.record_stub_batch_stored(
                                db_session, index_attempt_id, batch_num
                            )
                    with time_stage(
                        IndexAttemptStage.DOC_BATCH_ENQUEUE, index_attempt_id
                    ):
                        _dispatch_stub_batches(
                            app,
                            index_attempt_id=index_attempt_id,
                            cc_pair_id=cc_pair_id,
                            tenant_id=tenant_id,
                            is_backfill=is_backfill,
                            task_id=lister_task_id,
                        )
                    batch_num += 1
                    total_doc_batches_queued += 1
                    memory_tracer.increment_and_maybe_trace()
                    logger.info(
                        "Stored stub batch: batch_num=%s stubs=%s attempt=%s",
                        batch_num,
                        len(stub_batch),
                        index_attempt_id,
                    )
                    continue

                # below is all document processing task, so if no batch we can just continue
                if not document_batch:
                    continue

                doc_batch_cleaned = strip_null_characters(document_batch)

                # Resolve parent_hierarchy_raw_node_id to parent_hierarchy_node_id
                # using the Redis cache (just populated from hierarchy nodes
                # batch). A parent not stored yet gets a STUB node.
                set_document_parent_node_ids(
                    redis_client,
                    doc_batch_cleaned,
                    source=db_connector.source,
                    connector_id=db_connector.id,
                    credential_id=db_credential.id,
                )

                batch_description = []

                for doc in doc_batch_cleaned:
                    batch_description.append(doc.to_short_descriptor())

                    doc_size = 0
                    for section in doc.sections:
                        if (
                            isinstance(section, TextSection)
                            and section.text is not None
                        ):
                            doc_size += len(section.text)

                    if doc_size > INDEXING_SIZE_WARNING_THRESHOLD:
                        logger.warning(
                            "Document size: doc='%s' size=%s threshold=%s",
                            doc.to_short_descriptor(),
                            doc_size,
                            INDEXING_SIZE_WARNING_THRESHOLD,
                        )

                logger.debug("Indexing batch of documents: %s", batch_description)
                memory_tracer.increment_and_maybe_trace()

                with time_stage(IndexAttemptStage.DOC_BATCH_STORE, index_attempt_id):
                    batch_storage.store_batch(batch_num, doc_batch_cleaned)

                # Create processing task data. ``enqueue_time_ms`` is captured
                # right before send so QUEUE_WAIT measures the broker latency
                # and any docprocessing scheduling delay (not our own bookkeeping).
                # Queue document processing task
                with time_stage(IndexAttemptStage.DOC_BATCH_ENQUEUE, index_attempt_id):
                    send_docprocessing_batch(
                        app,
                        index_attempt_id=index_attempt_id,
                        cc_pair_id=cc_pair_id,
                        tenant_id=tenant_id,
                        batch_num=batch_num,
                        priority=docprocessing_priority,
                        is_backfill=is_backfill,
                        expires=None,
                    )

                batch_num += 1
                total_doc_batches_queued += 1
                document_count += len(doc_batch_cleaned)

                logger.info(
                    "Queued document processing batch: batch_num=%s docs=%s attempt=%s",
                    batch_num,
                    len(doc_batch_cleaned),
                    index_attempt_id,
                )

            CHECKPOINT_SIZE_CHECK_INTERVAL = 100
            if batch_num % CHECKPOINT_SIZE_CHECK_INTERVAL == 0:
                check_checkpoint_size(checkpoint)

            with get_session_with_current_tenant() as db_session:
                save_checkpoint(
                    db_session=db_session,
                    index_attempt_id=index_attempt_id,
                    checkpoint=checkpoint,
                )

            if backpressure is not None and checkpoint.has_more:
                backpressure.maybe_pause(raise_if_stopped)

        elapsed_time = time.monotonic() - start_time

        if lister_mode:
            _emit_listing_corpus_count(
                connector_runner.connector,
                checkpoint,
                index_attempt_id=index_attempt_id,
                cc_pair_id=cc_pair_id,
                source=db_connector.source,
                window_start=window_start,
                window_end=window_end,
                duration_ms=int(elapsed_time * 1000),
            )

        logger.info(
            "Document extraction completed: attempt=%s batches_queued=%s elapsed=%ss",
            index_attempt_id,
            total_doc_batches_queued,
            format(elapsed_time, ".2f"),
        )

        if not is_backfill:
            # A backfill reads only a part of the source. Any other run that
            # gets here read all of it and linked each parent that it yielded.
            with get_session_with_current_tenant() as db_session:
                mark_hierarchy_nodes_linked__no_commit(db_session, cc_pair_id)
                db_session.commit()

        # A failure can leave out documents the user still sees: then nothing
        # is removed, as a prune with an incomplete listing removes nothing.
        if listing_record is not None and total_failures == 0:
            remove_unlisted_rows(
                app,
                tenant_id,
                listing_record,
                cc_pair_id=cc_pair_id,
                connector_id=db_connector.id,
                credential_id=db_credential.id,
                source=db_connector.source,
            )

        # Set total batches in database to signal extraction completion.
        # Used by check_for_indexing to determine if the index attempt is complete.
        with get_session_with_current_tenant() as db_session:
            IndexingCoordination.set_total_batches(
                db_session=db_session,
                index_attempt_id=index_attempt_id,
                total_batches=batch_num,
            )

    except Exception as e:
        logger.exception(
            "Document extraction failed: attempt=%s error=%s", index_attempt_id, str(e)
        )

        # Do NOT clean up batches on failure; future runs will use those batches
        # while docfetching will continue from the saved checkpoint if one exists

        # The source can refuse the token after validation passed: it was
        # revoked during the run, or validation does not call the source. A
        # USER pair then stops as INVALID, as at validation. A connector
        # can wrap the error, so the chain is searched.
        if credential_error_in(e) is not None:
            _report_rejected_token(e, db_credential.integration_connection_id)
            if not is_backfill:
                _set_user_pair_invalid(cc_pair_id)

        if isinstance(e, ConnectorValidationError):
            # On validation errors during indexing, we want to cancel the indexing attempt
            # and mark the CCPair as invalid. This prevents the connector from being
            # used in the future until the credentials are updated.
            with get_session_with_current_tenant() as db_session_temp:
                logger.exception(
                    "Marking attempt %s as canceled due to validation error.",
                    index_attempt_id,
                )
                mark_attempt_canceled(
                    index_attempt_id,
                    db_session_temp,
                    reason=f"{CONNECTOR_VALIDATION_ERROR_MESSAGE_PREFIX}{str(e)}",
                )

                # A backfill may run a partial config, so its failure never
                # marks the pair invalid.
                if is_primary and not is_backfill:
                    if not index_attempt:
                        raise RuntimeError("Should never happen.")

                    VALIDATION_ERROR_THRESHOLD = 5

                    recent_index_attempts = get_recent_completed_attempts_for_cc_pair(
                        cc_pair_id=cc_pair_id,
                        search_settings_id=index_attempt.search_settings_id,
                        limit=VALIDATION_ERROR_THRESHOLD,
                        db_session=db_session_temp,
                    )
                    num_validation_errors = len(
                        [
                            index_attempt
                            for index_attempt in recent_index_attempts
                            if index_attempt.error_msg
                            and index_attempt.error_msg.startswith(
                                CONNECTOR_VALIDATION_ERROR_MESSAGE_PREFIX
                            )
                        ]
                    )

                    if num_validation_errors >= VALIDATION_ERROR_THRESHOLD:
                        logger.warning(
                            "Connector %s has %s consecutive validation errors. Marking the CC Pair as invalid.",
                            db_connector.id,
                            num_validation_errors,
                        )
                        update_connector_credential_pair(
                            db_session=db_session_temp,
                            connector_id=db_connector.id,
                            credential_id=db_credential.id,
                            status=ConnectorCredentialPairStatus.INVALID,
                        )
                        invalid_name = db_connector.name or f"cc_pair_{cc_pair_id}"
                        notify_admins_of_connector_alert(
                            db_session=db_session_temp,
                            cc_pair_id=cc_pair_id,
                            notif_type=NotificationType.CONNECTOR_INVALID,
                            title=f"Connector '{invalid_name}' has been marked invalid",
                            description=(
                                f"The {db_connector.source.value} connector failed "
                                "validation repeatedly, usually due to expired "
                                "credentials or revoked access. Update its "
                                "credentials to resume indexing."
                            ),
                        )
            raise e
        elif isinstance(e, ConnectorStopSignal):
            with get_session_with_current_tenant() as db_session_temp:
                logger.exception(
                    "Marking attempt %s as canceled due to stop signal.",
                    index_attempt_id,
                )
                mark_attempt_canceled(
                    index_attempt_id,
                    db_session_temp,
                    reason=str(e),
                )

        else:
            # Even under PERSISTENT_INDEXING an unattributed raise fails the attempt:
            # COMPLETED_WITH_ERRORS would advance past missed source data.
            mark_attempt_failed_unless_terminal(index_attempt_id, e)
            raise e

    finally:
        memory_tracer.stop()


def _emit_listing_corpus_count(
    connector: BaseConnector,
    checkpoint: ConnectorCheckpoint,
    *,
    index_attempt_id: int,
    cc_pair_id: int,
    source: DocumentSource,
    window_start: datetime,
    window_end: datetime,
    duration_ms: int,
) -> None:
    """Sends the fleet's corpus event when a listing ends, if the connector
    counts what it lists. Telemetry never fails the attempt."""
    if not isinstance(connector, CheckpointedSlimConnector):
        return
    try:
        counts = connector.listing_counts(
            checkpoint  # ty: ignore[invalid-argument-type]
        )
        if counts is None:
            return
        emit_corpus_count(
            index_attempt_id,
            cc_pair_id,
            source.value,
            window_start=window_start.timestamp(),
            window_end=window_end.timestamp(),
            duration_ms=duration_ms,
            docs_by_type=counts.docs_by_type,
            bytes_by_type=counts.bytes_by_type,
            partial=counts.partial,
        )
    except Exception:
        logger.exception(
            "Failed to send the corpus count of attempt %s", index_attempt_id
        )


def _fetch_or_list_runs(
    connector_runner: ConnectorRunner,
    checkpoint: ConnectorCheckpoint,
    window_start: datetime,
    window_end: datetime,
    index_attempt_id: int,
    lister_mode: bool,
) -> Generator[
    tuple[
        list[Document] | None,
        list[SlimDocumentStub] | None,
        list[HierarchyNode] | None,
        ConnectorFailure | None,
        ConnectorCheckpoint | None,
    ],
    None,
    None,
]:
    """One connector call. It yields document batches when docfetching
    fetches, and stub batches when it only lists."""
    connector = connector_runner.connector
    if lister_mode and isinstance(connector, CheckpointedSlimConnector):
        for stubs, nodes, failure, next_checkpoint in _timed_connector_runs(
            list_stub_batches(
                connector,
                checkpoint,
                window_start,
                window_end,
                INDEX_BATCH_SIZE,
                include_permissions=connector_runner.include_permissions,
            ),
            index_attempt_id,
        ):
            yield None, stubs, nodes, failure, next_checkpoint
        return
    for documents, nodes, failure, next_checkpoint in _timed_connector_runs(
        connector_runner.run(checkpoint), index_attempt_id
    ):
        yield documents, None, nodes, failure, next_checkpoint


def _dispatch_stub_batches(
    app: Celery,
    *,
    index_attempt_id: int,
    cc_pair_id: int,
    tenant_id: str,
    is_backfill: bool,
    task_id: str | None,
) -> None:
    from onyx.background.indexing.run_docconversion import dispatch_stub_batches

    dispatch_stub_batches(
        app,
        index_attempt_id=index_attempt_id,
        cc_pair_id=cc_pair_id,
        tenant_id=tenant_id,
        is_backfill=is_backfill,
        task_id=task_id,
    )


def set_document_parent_node_ids(
    redis_client: TenantRedisClient,
    documents: list[Document],
    *,
    source: DocumentSource,
    connector_id: int,
    credential_id: int,
) -> None:
    """Sets each document's parent hierarchy node id from its raw parent id,
    with the hierarchy cache. A parent that is not stored yet gets a STUB
    node. A document with no parent goes under the source root."""
    raw_parent_ids = [
        doc.parent_hierarchy_raw_node_id
        for doc in documents
        if doc.parent_hierarchy_raw_node_id is not None
    ]
    parent_node_ids: dict[str, int] = {}
    with get_session_with_current_tenant() as db_session:
        source_node_id = get_source_node_id_from_cache(redis_client, db_session, source)
        if source_node_id is not None and raw_parent_ids:
            parent_node_ids = resolve_parent_node_ids(
                redis_client=redis_client,
                db_session=db_session,
                source=source,
                source_node_id=source_node_id,
                raw_parent_ids=raw_parent_ids,
                connector_id=connector_id,
                credential_id=credential_id,
            )
    for doc in documents:
        raw_parent_id = doc.parent_hierarchy_raw_node_id
        doc.parent_hierarchy_node_id = (
            parent_node_ids.get(raw_parent_id, source_node_id)
            if raw_parent_id is not None
            else source_node_id
        )


def send_docprocessing_batch(
    app: Celery,
    *,
    index_attempt_id: int,
    cc_pair_id: int,
    tenant_id: str,
    batch_num: int,
    priority: OnyxCeleryPriority,
    is_backfill: bool,
    expires: int | None,
) -> None:
    """Counts a stored document batch as pending and sends its docprocessing
    task. Each caller chooses ``expires``: None only when nothing sends an
    expired batch again. ``enqueue_time_ms`` is taken right before the send, so QUEUE_WAIT
    measures the broker and the wait for a docprocessing slot."""
    processing_batch_data: dict[str, Any] = {
        "index_attempt_id": index_attempt_id,
        "cc_pair_id": cc_pair_id,
        "tenant_id": tenant_id,
        "batch_num": batch_num,  # 0-indexed
        "enqueue_time_ms": int(time.time() * 1000),
    }
    # Sent only when set, so a worker from before backfills still accepts
    # normal batches during a rolling upgrade.
    if is_backfill:
        processing_batch_data["is_backfill"] = True
    try:
        RedisDocprocessing(
            index_attempt_id, get_redis_client(tenant_id=tenant_id)
        ).incr_pending()
    except Exception:
        logger.debug(
            "Failed to increment pending counter for attempt %s",
            index_attempt_id,
            exc_info=True,
        )
    # Docfetching sends no expiry: the task carries a fetched batch, and a big
    # run can wait hours for a docprocessing worker. An expired task would
    # leave its batch unprocessed. Docconversion sends an expiry, because its
    # stalled-chain check sends a dropped batch again.
    app.send_task(
        OnyxCeleryTask.DOCPROCESSING_TASK,
        kwargs=processing_batch_data,
        queue=OnyxCeleryQueues.DOCPROCESSING,
        priority=priority,
        expires=expires,
    )


def cache_and_upsert_hierarchy_nodes(
    db_connector: Connector,
    db_credential: Credential,
    is_connector_public: bool,
    hierarchy_node_batch: list[HierarchyNode],
    new_parent_backfill: NewParentBackfill | None,
    *,
    claim_only: bool,
) -> int:
    hierarchy_node_batch_cleaned = sanitize_hierarchy_nodes_for_postgres(
        hierarchy_node_batch
    )
    with get_session_with_current_tenant() as db_session:
        hierarchy_node_batch_cleaned = apply_email_aliases_for_indexing_write(
            db_session, db_connector.id, db_credential.id, hierarchy_node_batch_cleaned
        )
        upserted_nodes = persist_hierarchy_nodes_for_cc_pair(
            db_session=db_session,
            nodes=hierarchy_node_batch_cleaned,
            source=db_connector.source,
            connector_id=db_connector.id,
            credential_id=db_credential.id,
            is_connector_public=is_connector_public,
            new_parent_backfill=new_parent_backfill,
            claim_only=claim_only,
        )

        # Cache in Redis for fast ancestor resolution during doc processing
        redis_client = get_redis_client()
        cache_entries = [
            HierarchyNodeCacheEntry.from_db_model(node) for node in upserted_nodes
        ]
        cache_hierarchy_nodes_batch(
            redis_client=redis_client,
            source=db_connector.source,
            entries=cache_entries,
        )
    return len(hierarchy_node_batch_cleaned)


def reissue_old_batches(
    batch_storage: DocumentBatchStorage,
    index_attempt_id: int,
    cc_pair_id: int,
    tenant_id: str,
    app: Celery,
    most_recent_attempt_id: int | None,
    priority: OnyxCeleryPriority,
) -> int:
    """Moves the batches a previous attempt left in the file store to this
    attempt and sends a docprocessing task for each. Returns the number for this
    attempt's next new batch.

    The previous attempt's docprocessing tasks can still run. Each one counts
    its batch in completed_batches before it deletes the batch. So after the
    move, a fresh read of the count covers every batch that was not moved. A
    batch can be in both, which only leaves an unused batch number. The count
    can also come from a later attempt than the one that stored the batches
    (one that failed before it fetched anything), so the next number is also
    kept above every moved batch.

    The caller must not hold a session open: the move takes one file-store
    call per batch. The writes after the move use a short session of their own.
    """
    old_batches = batch_storage.get_all_batches_for_cc_pair()
    source_attempt_ids = {
        path_info.index_attempt_id
        for batch_name in old_batches
        if (path_info := batch_storage.extract_path_info(batch_name)) is not None
    } - {index_attempt_id}
    moved_batches = batch_storage.update_old_batches_to_new_index_attempt(old_batches)
    moved_batch_nums: list[int] = []
    for batch_id in moved_batches:
        path_info = batch_storage.extract_path_info(batch_id)
        if path_info is None:
            raise RuntimeError(f"Could not extract path info from batch {batch_id}")
        moved_batch_nums.append(path_info.batch_num)

    with get_session_with_current_tenant() as db_session:
        # The moved batches reference the files (raw files, sheet CSVs) their
        # attempts staged. Retag those files to this attempt, so the
        # start-of-run sweep keeps them and this attempt's end cleanup reaps
        # them.
        retag_staged_files_to_attempt__no_commit(
            db_session,
            cc_pair_id=cc_pair_id,
            tenant_id=tenant_id,
            from_attempt_ids=source_attempt_ids,
            to_attempt_id=index_attempt_id,
        )
        old_completed_batches = (
            IndexingCoordination.get_completed_batches(
                db_session, most_recent_attempt_id
            )
            if most_recent_attempt_id is not None
            else 0
        )
        next_batch_num = max(
            [old_completed_batches + len(moved_batch_nums)]
            + [batch_num + 1 for batch_num in moved_batch_nums]
        )
        # Completion needs completed_batches to reach the final batch number,
        # so the batch numbers this attempt never processes count as
        # completed. Set before the tasks go out, so their increments are not
        # overwritten.
        IndexingCoordination.set_completed_batches__no_commit(
            db_session, index_attempt_id, next_batch_num - len(moved_batch_nums)
        )
        db_session.commit()

    for batch_id, batch_num in zip(moved_batches, moved_batch_nums, strict=True):
        logger.info(
            "Re-issuing docprocessing task for batch %s for index attempt %s",
            batch_id,
            index_attempt_id,
        )

        try:
            RedisDocprocessing(
                index_attempt_id,
                get_redis_client(),
            ).incr_pending()
        except Exception:
            logger.debug(
                "Failed to increment pending counter for attempt %s",
                index_attempt_id,
                exc_info=True,
            )
        app.send_task(  # celery-expires: allow (a dropped batch stalls its attempt)
            OnyxCeleryTask.DOCPROCESSING_TASK,
            kwargs={
                "index_attempt_id": index_attempt_id,
                "cc_pair_id": cc_pair_id,
                "tenant_id": tenant_id,
                "batch_num": batch_num,  # use same batch num as previously
                # Use current time (not the original send time) so QUEUE_WAIT
                # measures wait time for *this* reissue, not stale latency from
                # the prior attempt.
                "enqueue_time_ms": int(time.time() * 1000),
            },
            queue=OnyxCeleryQueues.DOCPROCESSING,
            priority=priority,
        )

    logger.info(
        "Starting from batch %s due to re-issued batches: %s, completed batches: %s",
        next_batch_num,
        moved_batches,
        old_completed_batches,
    )
    return next_batch_num
