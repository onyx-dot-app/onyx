from datetime import datetime
from http import HTTPStatus
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from onyx.auth.permissions import has_global_permission, require_permission
from onyx.auth.scoped_permissions import assert_within_scope
from onyx.background.celery.tasks.pruning.tasks import (
    has_scheduled_prune,
    try_creating_prune_generator_task,
)
from onyx.background.celery.tasks.shared.prune_records import (
    reset_prune_and_cancel_sync_record,
)
from onyx.background.celery.versioned_apps.client import app as client_app
from onyx.background.indexing.models import IndexAttemptErrorPydantic
from onyx.configs.constants import (
    CHECK_FOR_INDEXING_EXPIRES_SECONDS,
    PUBLIC_API_TAGS,
    OnyxCeleryPriority,
    OnyxCeleryTask,
)
from onyx.connectors.capabilities import CredentialCapability
from onyx.connectors.capability_checks.applicability import get_applicable_capabilities
from onyx.connectors.capability_checks.indexing_hold import get_first_indexing_hold
from onyx.connectors.capability_checks.indexing_hold_models import IndexingHold
from onyx.connectors.capability_checks.registry import has_named_capability_checks
from onyx.connectors.exceptions import ValidationError
from onyx.connectors.factory import validate_ccpair_for_user
from onyx.connectors.pairing_access import validate_pairing_access
from onyx.connectors.personal_index.search_time_check import (
    validate_search_time_check,
)
from onyx.db.cc_pair_run_resolution import (
    resolve_errors_without_retry__no_commit,
    resolve_runs__no_commit,
)
from onyx.db.cc_pair_runs import (
    count_matching_runs,
    get_resolvable_runs,
    resolve_matching_runs__no_commit,
)
from onyx.db.cc_pair_runs_models import CCPairRunFilter
from onyx.db.connector import fetch_connector_by_id, set_connector_check_frequency
from onyx.db.connector_credential_pair import (
    TEMPLATE_PAIRING_REFUSAL,
    CCPairAccessLevel,
    add_credential_to_connector,
    get_cc_pair_groups_for_ids,
    get_cc_pair_ids_for_connector,
    get_connector_credential_pair,
    get_connector_credential_pair_for_user,
    get_connector_credential_pair_from_id_for_user,
    get_readable_connector_credential_pair_for_user,
    lock_connector_credential_pair_row,
    remove_credential_from_connector,
    reserve_connector_slot__no_commit,
    stamp_indexing_hold_release,
    update_connector_credential_pair_from_id,
    verify_user_can_manage_all_cc_pairs,
    verify_user_has_access_to_cc_pair,
)
from onyx.db.connector_edit_requests import request_prune__no_commit
from onyx.db.credentials import fetch_credential_by_id_for_user
from onyx.db.document import (
    get_document_counts_for_cc_pairs,
    get_document_type_breakdown_for_cc_pair,
    get_documents_for_cc_pair,
)
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import (
    AccessType,
    CCPairRunErrors,
    CCPairRunKind,
    CCPairRunStatusGroup,
    ConnectorCredentialPairStatus,
    ConnectorManageRole,
    IndexAttemptErrorOrder,
    IndexingStatus,
    Permission,
    PermissionSyncStatus,
    SyncType,
    UsageType,
)
from onyx.db.index_attempt import (
    OpenErrorCounts,
    cancel_waiting_index_attempt__no_commit,
    count_index_attempt_errors_for_cc_pair,
    count_index_attempts_for_cc_pair,
    get_error_counts_for_index_attempts,
    get_index_attempt,
    get_index_attempt_errors_with_document_names_for_cc_pair,
    get_latest_index_attempt_for_cc_pair_id,
    get_latest_successful_index_attempt_for_cc_pair_id,
    get_open_error_counts_for_index_attempts,
    get_paginated_index_attempts_for_cc_pair_id,
    get_queue_positions,
    get_unfinished_index_attempts_for_cc_pair,
    get_waiting_index_attempt,
    has_queued_index_attempt,
)
from onyx.db.index_attempt_metrics import get_stage_metrics_for_attempt
from onyx.db.indexing_coordination import IndexingCoordination
from onyx.db.models import (
    ConnectorCredentialPair,
    IndexAttempt,
    User,
)
from onyx.db.permission_sync_attempt import (
    cancel_locked_or_queued_doc_permission_sync_attempt__no_commit,
    cancel_queued_external_group_sync_attempt__no_commit,
    get_latest_doc_permission_sync_attempt_for_cc_pair,
    get_sync_health_by_pair,
    lock_open_doc_permission_sync_attempt__no_commit,
    shared_group_sync_sources,
)
from onyx.db.personal_index import is_template
from onyx.db.search_settings import get_current_search_settings
from onyx.db.sync_record import fetch_latest_sync_record
from onyx.db.usage import UsageLimitExceededError, counts_as_connector
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.redis.redis_connector import RedisConnector
from onyx.redis.redis_connector_utils import get_deletion_attempt_snapshot

# no-direct-redis: allow client for a Celery task helper
from onyx.redis.redis_pool import get_redis_client
from onyx.redis.redis_tenant_work_gating import maybe_mark_tenant_active
from onyx.server.documents.cc_pair_runs_feed import (
    connector_supports_targeted_reindex,
    fetch_run_feed,
    open_level_filters,
)
from onyx.server.documents.cc_pair_throughput import (
    MAX_THROUGHPUT_BINS,
    MAX_TZ_OFFSET_MINUTES,
    MIN_THROUGHPUT_BINS,
    throughput_of,
)
from onyx.server.documents.credential import credential_ids_to_mask
from onyx.server.documents.hierarchy_breakdown import build_cc_pair_hierarchy_breakdown
from onyx.server.documents.models import (
    CCPairDocumentTypeBreakdown,
    CCPairFullInfo,
    CCPairHierarchyBreakdown,
    CCPairRunLevel,
    CCPairRunsResolvableCountResponse,
    CCPairRunsResolveMatchingRequest,
    CCPairRunsResolveMatchingResponse,
    CCPairRunsResolveRequest,
    CCPairRunsResolveResponse,
    CCPairRunsResponse,
    CCPairThroughputResponse,
    CCPairThroughputWindow,
    CCPropertyUpdateRequest,
    CCStatusUpdateRequest,
    ConnectorCredentialPairIdentifier,
    ConnectorCredentialPairMetadata,
    DocumentSyncStatus,
    IndexAttemptErrorsResolveRequest,
    IndexAttemptErrorsResolveResponse,
    IndexAttemptSnapshot,
    IndexAttemptStageMetricSnapshot,
    IndexAttemptStageMetricsResponse,
    PaginatedReturn,
    synthesize_unaccounted,
)
from onyx.server.models import StatusResponse
from onyx.server.usage_limits import (
    check_connector_cap,
    playground_cap,
    refuse_usage,
)
from onyx.utils.audit import (
    AuditAction,
    AuditOutcome,
    actor_from_user,
    emit_audit_event,
)
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()
router = APIRouter(prefix="/manage")

_PERMISSION_SYNC_PAUSE_REASON = "Canceled: the connector was paused"


def _get_readable_cc_pair(
    cc_pair_id: int, db_session: Session, user: User
) -> ConnectorCredentialPair | None:
    """Fetch a cc-pair for the detail page and its sub-resources."""
    return get_readable_connector_credential_pair_for_user(cc_pair_id, db_session, user)


def _get_readable_cc_pair_or_raise(
    cc_pair_id: int, db_session: Session, user: User
) -> ConnectorCredentialPair:
    """Same as _get_readable_cc_pair, but 403s when the caller cannot read the pair."""
    cc_pair = _get_readable_cc_pair(cc_pair_id, db_session, user)
    if cc_pair is None:
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "CC Pair not found for current user permissions",
        )
    return cc_pair


def _get_operated_cc_pair_or_raise(
    cc_pair_id: int, db_session: Session, user: User
) -> ConnectorCredentialPair:
    """Same as _get_readable_cc_pair_or_raise, but 403s unless the caller also operates the pair."""
    if not verify_user_has_access_to_cc_pair(
        cc_pair_id, db_session, user, CCPairAccessLevel.OPERATE
    ):
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "You do not have access to this connector",
        )
    return _get_readable_cc_pair_or_raise(cc_pair_id, db_session, user)


@router.get("/admin/cc-pair/{cc_pair_id}/index-attempts", tags=PUBLIC_API_TAGS)
def get_cc_pair_index_attempts(
    cc_pair_id: int,
    page_num: int = Query(0, ge=0),
    page_size: int = Query(10, ge=1, le=1000),
    user: User = Depends(
        require_permission(Permission.READ_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> PaginatedReturn[IndexAttemptSnapshot]:
    _get_readable_cc_pair_or_raise(cc_pair_id, db_session, user)

    total_count = count_index_attempts_for_cc_pair(
        db_session=db_session,
        cc_pair_id=cc_pair_id,
    )
    index_attempts = get_paginated_index_attempts_for_cc_pair_id(
        db_session=db_session,
        cc_pair_id=cc_pair_id,
        page=page_num,
        page_size=page_size,
    )
    attempt_ids = [index_attempt.id for index_attempt in index_attempts]
    error_counts = get_error_counts_for_index_attempts(
        db_session=db_session, index_attempt_ids=attempt_ids
    )
    open_counts = get_open_error_counts_for_index_attempts(
        db_session=db_session, index_attempt_ids=attempt_ids
    )
    no_errors = OpenErrorCounts()
    return PaginatedReturn(
        items=[
            IndexAttemptSnapshot.from_index_attempt_db_model(
                index_attempt,
                error_count=error_counts.get(index_attempt.id, 0),
                open_error_count=open_counts.get(index_attempt.id, no_errors).total,
                open_doc_error_count=open_counts.get(index_attempt.id, no_errors).docs,
            )
            for index_attempt in index_attempts
        ],
        total_items=total_count,
    )


@router.get("/admin/index-attempt/{index_attempt_id}/stage-metrics")
def get_index_attempt_stage_metrics(
    index_attempt_id: int,
    user: User = Depends(
        require_permission(Permission.READ_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> IndexAttemptStageMetricsResponse:
    """Return the per-stage timing breakdown for a single ``IndexAttempt``.

    Returned in pipeline (enum declaration) order, which the frontend renders
    as-is. Auth: caller must have at least read access to the cc-pair that
    owns the attempt.
    """
    index_attempt = get_index_attempt(
        db_session=db_session,
        index_attempt_id=index_attempt_id,
    )
    if index_attempt is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Index attempt not found")

    if (
        _get_readable_cc_pair(
            index_attempt.connector_credential_pair_id, db_session, user
        )
        is None
    ):
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "You do not have access to this index attempt",
        )

    metrics = get_stage_metrics_for_attempt(
        db_session=db_session,
        index_attempt_id=index_attempt_id,
    )
    stages = [IndexAttemptStageMetricSnapshot.from_db_model(m) for m in metrics]
    # Append the BATCH_UNACCOUNTED residual (the frontend sorts, so order is fine).
    unaccounted = synthesize_unaccounted(stages)
    if unaccounted is not None:
        stages.append(unaccounted)
    return IndexAttemptStageMetricsResponse(
        index_attempt_id=index_attempt_id,
        stages=stages,
    )


_RUNS_MAX_PAGE_SIZE = 50


def _cc_pair_run_kinds(
    db_session: Session, cc_pair: ConnectorCredentialPair
) -> list[CCPairRunKind]:
    """Indexing always, the permission syncs a perm-synced pair's source runs,
    pruning when the pair has a prune schedule or has ever pruned, and the
    checks of a source that names some."""
    source = cc_pair.connector.source
    kinds = [CCPairRunKind.INDEXING]
    if cc_pair.access_type.is_perm_synced():
        capabilities = get_applicable_capabilities(source)
        if CredentialCapability.DOC_PERMISSION_SYNC in capabilities:
            kinds.append(CCPairRunKind.DOC_PERMISSION_SYNC)
        if CredentialCapability.EXTERNAL_GROUP_SYNC in capabilities:
            kinds.append(CCPairRunKind.GROUP_SYNC)
    # The pruning beat's gate, plus a manual prune: a file connector never prunes.
    if (
        has_scheduled_prune(db_session, cc_pair)
        or fetch_latest_sync_record(db_session, cc_pair.id, SyncType.PRUNING)
        is not None
    ):
        kinds.append(CCPairRunKind.PRUNING)
    if has_named_capability_checks(source):
        kinds.append(CCPairRunKind.CHECKS)
    return kinds


@router.get("/admin/cc-pair/{cc_pair_id}/runs")
def get_cc_pair_runs(
    cc_pair_id: int,
    page_num: int = Query(0, ge=0),
    page_size: int = Query(10, ge=1, le=_RUNS_MAX_PAGE_SIZE),
    since: datetime | None = Query(None),
    until: datetime | None = Query(None),
    kinds: list[CCPairRunKind] | None = Query(None),
    status_groups: list[CCPairRunStatusGroup] | None = Query(None),
    q: str | None = Query(None, max_length=200),
    errors: CCPairRunErrors | None = Query(None),
    superseded: bool | None = Query(None),
    resolved: bool | None = Query(None),
    user: User = Depends(
        require_permission(Permission.READ_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> CCPairRunsResponse:
    """The pair's index attempts and permission syncs as one feed, newest
    first. ``since`` and ``until`` window on creation time, ``until``
    exclusive, though a run still going is listed however old it is. ``q``
    matches error messages, including an index attempt's document errors and
    a group sync's failed users and groups, ``errors`` keeps only runs with
    such errors, open or resolved, ``superseded`` leaves out or keeps the
    failed runs a newer run of their kind followed, and ``resolved`` the runs
    an admin resolved."""
    cc_pair = get_readable_connector_credential_pair_for_user(
        cc_pair_id, db_session, user
    )
    if cc_pair is None:
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "CC Pair not found for current user permissions",
        )
    pair_kinds = _cc_pair_run_kinds(db_session, cc_pair)
    wanted = [kind for kind in pair_kinds if kinds is None or kind in kinds]
    groups = None if status_groups is None else set(status_groups)
    run_filter = CCPairRunFilter(
        cc_pair_ids=[cc_pair_id],
        source=cc_pair.connector.source,
        shared_sources=set(),
        since=since,
        until=until,
        error_query=(q or "").strip() or None,
        status_groups=groups,
        errors=errors,
        superseded=superseded,
        resolved=resolved,
    )
    feed = fetch_run_feed(db_session, wanted, run_filter, page_num, page_size)
    return CCPairRunsResponse(
        items=feed.items,
        total_items=feed.total_items,
        kinds=pair_kinds,
        status_counts=feed.status_counts,
    )


@router.post("/admin/cc-pair/{cc_pair_id}/runs/resolve")
def resolve_cc_pair_runs(
    cc_pair_id: int,
    request: CCPairRunsResolveRequest,
    user: User = Depends(
        require_permission(Permission.MANAGE_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> CCPairRunsResolveResponse:
    """Marks failed runs, or runs with open document errors, of the pair's feed
    resolved and closes their errors so far without retry. They keep their
    status; the feed moves them out of the open failures and errors. Takes the
    targeted reindex's permissions."""
    cc_pair = _get_operated_cc_pair_or_raise(cc_pair_id, db_session, user)
    wanted = list(dict.fromkeys((run.kind, run.attempt_id) for run in request.runs))
    run_filter = CCPairRunFilter(
        cc_pair_ids=[cc_pair_id],
        source=cc_pair.connector.source,
        shared_sources=set(),
        since=None,
        until=None,
        error_query=None,
        status_groups=None,
        errors=None,
        superseded=None,
        resolved=None,
    )
    resolvable = get_resolvable_runs(
        db_session, _cc_pair_run_kinds(db_session, cc_pair), run_filter, wanted
    )
    if len(resolvable) != len(wanted):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Only this connector's failed runs or runs with open errors resolve.",
        )
    resolved_count = len(resolve_runs__no_commit(db_session, resolvable, user.id))
    db_session.commit()
    emit_audit_event(
        AuditAction.CC_PAIR_UPDATE,
        AuditOutcome.SUCCESS,
        actor=actor_from_user(user),
        resource_type="cc_pair",
        resource_id=cc_pair_id,
        extra={
            "resolved_runs": [
                {"kind": kind.value, "attempt_id": run_id} for kind, run_id in wanted
            ]
        },
    )
    return CCPairRunsResolveResponse(resolved_count=resolved_count)


def _pair_open_levels(
    cc_pair_id: int,
    request: CCPairRunsResolveMatchingRequest,
    user: User,
    db_session: Session,
) -> tuple[list[CCPairRunKind], list[CCPairRunFilter]]:
    """The run kinds and the per-level filters of the open runs the request
    names on a pair the caller operates."""
    if request.cc_pair_ids:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, "cc_pair_ids is for the fleet routes only."
        )
    cc_pair = _get_operated_cc_pair_or_raise(cc_pair_id, db_session, user)
    kinds = [
        kind
        for kind in _cc_pair_run_kinds(db_session, cc_pair)
        if request.kinds is None or kind in request.kinds
    ]
    run_filters = open_level_filters(
        request, [cc_pair_id], cc_pair.connector.source, set()
    )
    return kinds, run_filters


@router.get("/admin/cc-pair/{cc_pair_id}/runs/resolvable-count")
def get_resolvable_cc_pair_runs_count(
    cc_pair_id: int,
    level: CCPairRunLevel | None = Query(None),
    q: str | None = Query(None, max_length=200),
    since: datetime | None = Query(None),
    until: datetime | None = Query(None),
    kinds: list[CCPairRunKind] | None = Query(None),
    # Annotated, so a direct call that omits it gets None, not a Query object.
    status_groups: Annotated[list[CCPairRunStatusGroup] | None, Query()] = None,
    user: User = Depends(
        require_permission(Permission.MANAGE_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> CCPairRunsResolvableCountResponse:
    """How many runs ``resolve-matching`` would mark for the same filter."""
    request = CCPairRunsResolveMatchingRequest(
        level=level,
        q=q,
        since=since,
        until=until,
        kinds=kinds,
        status_groups=status_groups,
    )
    wanted, run_filters = _pair_open_levels(cc_pair_id, request, user, db_session)
    return CCPairRunsResolvableCountResponse(
        count=count_matching_runs(db_session, wanted, run_filters)
    )


@router.post("/admin/cc-pair/{cc_pair_id}/runs/resolve-matching")
def resolve_matching_cc_pair_runs(
    cc_pair_id: int,
    request: CCPairRunsResolveMatchingRequest,
    user: User = Depends(
        require_permission(Permission.MANAGE_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> CCPairRunsResolveMatchingResponse:
    """Marks every open run of the requested level, or of every level, that
    the pair's feed lists for the filter resolved, and returns how many."""
    kinds, run_filters = _pair_open_levels(cc_pair_id, request, user, db_session)
    resolved = resolve_matching_runs__no_commit(db_session, kinds, run_filters, user.id)
    db_session.commit()
    count = sum(resolved.values())
    emit_audit_event(
        AuditAction.CC_PAIR_UPDATE,
        AuditOutcome.SUCCESS,
        actor=actor_from_user(user),
        resource_type="cc_pair",
        resource_id=cc_pair_id,
        extra={"resolved_matching_runs": count},
    )
    return CCPairRunsResolveMatchingResponse(
        resolved_count=count, cc_pair_ids=sorted(resolved)
    )


@router.get("/admin/cc-pair/{cc_pair_id}/throughput")
def get_cc_pair_throughput(
    cc_pair_id: int,
    window: CCPairThroughputWindow = Query(CCPairThroughputWindow.HOURS_24),
    bins: Annotated[
        int | None, Query(ge=MIN_THROUGHPUT_BINS, le=MAX_THROUGHPUT_BINS)
    ] = None,
    tz_offset_minutes: Annotated[
        int,
        Query(
            ge=-MAX_TZ_OFFSET_MINUTES,
            le=MAX_TZ_OFFSET_MINUTES,
            description="The caller's UTC offset in minutes, east positive.",
        ),
    ] = 0,
    user: User = Depends(
        require_permission(Permission.READ_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> CCPairThroughputResponse:
    """Estimates the documents the pair indexed in each of ``bins`` equal
    slices of the window (the window's default count without it, see
    ``docs_indexed_per_slice``), and lists the runs that overlap it, also per
    slice."""
    if (
        get_readable_connector_credential_pair_for_user(cc_pair_id, db_session, user)
        is None
    ):
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "CC Pair not found for current user permissions",
        )
    return throughput_of(db_session, [cc_pair_id], window, bins, tz_offset_minutes)


def _cancel_index_attempt__no_commit(
    db_session: Session, attempt: IndexAttempt, reason: str
) -> str | None:
    """Cancels an active attempt the way a pause does. A first attempt that
    waits for the capability checks has no task to see a cancel request, so it
    ends now and stays undispatched. Any other gets the request its task reads.
    Returns the task id to revoke after the caller commits. A retry's task
    serves every pair of its job, so it is never revoked."""
    if attempt.celery_task_id is None and cancel_waiting_index_attempt__no_commit(
        db_session, attempt.id, reason
    ):
        return None
    IndexingCoordination.request_cancellation__no_commit(db_session, attempt.id)
    if attempt.targeted_reindex_job_id is not None:
        return None
    return attempt.celery_task_id


def _cancel_permission_syncs_for_pause__no_commit(
    db_session: Session, cc_pair_id: int, locked_doc_sync_attempt_id: int | None
) -> None:
    """Cancels the doc permission sync the pause locked before the pair's row
    lock, a queued doc sync, and a queued group sync, scheduled or manual.
    Commit it with the PAUSED status: a cancel committed earlier frees the
    pair's sync lock while the beat still sees the pair ACTIVE.

    Nothing here waits for a running sync's writes, which can need the pair's
    row (see lock_connector_credential_pair_row). A doc sync that started
    between the two locks is left to stop on the stop signal. A running group
    sync is left to finish: a run marks the pair's group memberships stale as
    it starts, and the next run deletes the ones still stale before it adds
    them back, so a stopped run would take users' access away after resume."""
    doc_sync_attempt_id = (
        cancel_locked_or_queued_doc_permission_sync_attempt__no_commit(
            cc_pair_id,
            locked_doc_sync_attempt_id,
            db_session,
            reason=_PERMISSION_SYNC_PAUSE_REASON,
        )
    )
    group_sync_attempt_id = cancel_queued_external_group_sync_attempt__no_commit(
        cc_pair_id, db_session, reason=_PERMISSION_SYNC_PAUSE_REASON
    )
    if doc_sync_attempt_id is not None or group_sync_attempt_id is not None:
        logger.info(
            "Canceled permission sync attempts due to connector pause: "
            "cc_pair=%s doc_sync_attempt=%s group_sync_attempt=%s",
            cc_pair_id,
            doc_sync_attempt_id,
            group_sync_attempt_id,
        )


@router.post("/admin/index-attempt/{index_attempt_id}/cancel")
def cancel_index_attempt(
    index_attempt_id: int,
    user: User = Depends(
        require_permission(Permission.MANAGE_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> None:
    """Cancels one running or queued index attempt of a pair the caller operates."""
    attempt = get_index_attempt(db_session, index_attempt_id)
    if attempt is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Index attempt not found")
    if not verify_user_has_access_to_cc_pair(
        attempt.connector_credential_pair_id,
        db_session,
        user,
        CCPairAccessLevel.OPERATE,
    ):
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "You do not have access to this index attempt",
        )
    if attempt.status.is_terminal():
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, "Index attempt is not running.")

    task_id = _cancel_index_attempt__no_commit(
        db_session, attempt, reason="Canceled by a user."
    )
    db_session.commit()
    if task_id:
        client_app.control.revoke(task_id)
    emit_audit_event(
        AuditAction.CC_PAIR_UPDATE,
        AuditOutcome.SUCCESS,
        actor=actor_from_user(user),
        resource_type="cc_pair",
        resource_id=attempt.connector_credential_pair_id,
        extra={"canceled_index_attempt_id": index_attempt_id},
    )


def _get_indexing_hold(
    db_session: Session, cc_pair: ConnectorCredentialPair, *, can_operate: bool
) -> IndexingHold | None:
    """The hold on the pair's first index attempt, with the attempt that waits
    when it is created. The failed checks are report internals, which are
    management data, so a viewer who cannot operate the pair gets only the
    reason."""
    hold = get_first_indexing_hold(db_session, cc_pair)
    if hold is None:
        return None
    waiting = get_waiting_index_attempt(
        db_session, cc_pair.id, get_current_search_settings(db_session).id
    )
    return IndexingHold(
        reason=hold.reason,
        failed_checks=hold.failed_checks if can_operate else [],
        index_attempt_id=waiting.id if waiting is not None else None,
    )


@router.get("/admin/cc-pair/{cc_pair_id}", tags=PUBLIC_API_TAGS)
def get_cc_pair_full_info(
    cc_pair_id: int,
    user: User = Depends(
        require_permission(Permission.READ_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> CCPairFullInfo:
    tenant_id = get_current_tenant_id()

    # this route needs both halves of _get_readable_cc_pair, so it fetches them directly
    operable_cc_pair = get_connector_credential_pair_from_id_for_user(
        cc_pair_id, db_session, user, CCPairAccessLevel.OPERATE
    )
    cc_pair = (
        get_connector_credential_pair_from_id_for_user(
            cc_pair_id, db_session, user, CCPairAccessLevel.READ
        )
        or operable_cc_pair
    )
    if not cc_pair:
        raise OnyxError(
            OnyxErrorCode.NOT_FOUND,
            "CC Pair not found for current user permissions",
        )
    can_operate = operable_cc_pair is not None
    can_edit = can_operate and verify_user_has_access_to_cc_pair(
        cc_pair_id, db_session, user, CCPairAccessLevel.EDIT
    )

    document_count_info_list = list(
        get_document_counts_for_cc_pairs(
            db_session=db_session,
            cc_pairs=[
                ConnectorCredentialPairIdentifier(
                    connector_id=cc_pair.connector_id,
                    credential_id=cc_pair.credential_id,
                )
            ],
        )
    )
    documents_indexed = (
        document_count_info_list[0][-1] if document_count_info_list else 0
    )

    latest_attempt = get_latest_index_attempt_for_cc_pair_id(
        db_session=db_session,
        connector_credential_pair_id=cc_pair_id,
        secondary_index=False,
        only_finished=False,
    )

    latest_successful_attempt = get_latest_successful_index_attempt_for_cc_pair_id(
        db_session=db_session,
        connector_credential_pair_id=cc_pair_id,
    )

    latest_permission_sync_attempt = None
    if cc_pair.access_type.is_perm_synced():
        latest_permission_sync_attempt = (
            get_latest_doc_permission_sync_attempt_for_cc_pair(
                db_session=db_session,
                connector_credential_pair_id=cc_pair_id,
            )
        )

    doc_sync_states, group_sync_states = get_sync_health_by_pair(
        db_session, [cc_pair], shared_group_sync_sources()
    )

    return CCPairFullInfo.from_models(
        cc_pair_model=cc_pair,
        mask_credential_prefix=bool(
            credential_ids_to_mask([cc_pair.credential], user, db_session)
        ),
        is_connectors_admin=has_global_permission(user, Permission.MANAGE_CONNECTORS),
        can_edit=can_edit,
        groups=[
            relationship.user_group_id
            for relationship in get_cc_pair_groups_for_ids(db_session, [cc_pair_id])
            # A group update tombstones the old row until the sync clears it, so
            # an unfiltered read reports groups the pair has already left.
            if relationship.is_current
        ],
        number_of_index_attempts=count_index_attempts_for_cc_pair(
            db_session=db_session,
            cc_pair_id=cc_pair_id,
        ),
        last_index_attempt=latest_attempt,
        last_successful_index_time=(
            latest_successful_attempt.time_started
            if latest_successful_attempt
            else None
        ),
        latest_deletion_attempt=get_deletion_attempt_snapshot(
            connector_id=cc_pair.connector_id,
            credential_id=cc_pair.credential_id,
            db_session=db_session,
            tenant_id=tenant_id,
        ),
        num_docs_indexed=documents_indexed,
        is_editable_for_current_user=can_operate,
        indexing_hold=_get_indexing_hold(db_session, cc_pair, can_operate=can_operate),
        indexing=bool(
            latest_attempt and latest_attempt.status == IndexingStatus.IN_PROGRESS
        ),
        last_permission_sync_attempt_status=(
            latest_permission_sync_attempt.status
            if latest_permission_sync_attempt
            else None
        ),
        permission_syncing=bool(
            latest_permission_sync_attempt
            and latest_permission_sync_attempt.status
            == PermissionSyncStatus.IN_PROGRESS
        ),
        last_permission_sync_attempt_finished=(
            latest_permission_sync_attempt.time_finished
            if latest_permission_sync_attempt
            else None
        ),
        last_permission_sync_attempt_error_message=(
            latest_permission_sync_attempt.error_message
            if latest_permission_sync_attempt
            else None
        ),
        supports_targeted_reindex=connector_supports_targeted_reindex(
            cc_pair.connector.source, cc_pair.connector.input_type
        ),
        has_named_checks=has_named_capability_checks(cc_pair.connector.source),
        # The queue scan reads every queued attempt, so only a pair with one in
        # line, a backfill included, pays for it on the page's poll.
        queue_position=(
            get_queue_positions(db_session).get(cc_pair_id)
            if has_queued_index_attempt(db_session, cc_pair_id)
            else None
        ),
        permission_sync_state=doc_sync_states.get(cc_pair.id),
        group_sync_state=group_sync_states.get(cc_pair.id),
    )


@router.get("/admin/cc-pair/{cc_pair_id}/hierarchy-breakdown")
def get_cc_pair_hierarchy_breakdown(
    cc_pair_id: int,
    user: User = Depends(
        require_permission(Permission.READ_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> CCPairHierarchyBreakdown | None:
    """Document counts per hierarchy node (e.g. Confluence spaces). None until
    the pair has a successful index attempt. A separate route, because the count
    reads every document of the pair and the detail page must load fast."""
    cc_pair = _get_readable_cc_pair_or_raise(cc_pair_id, db_session, user)
    return build_cc_pair_hierarchy_breakdown(db_session, cc_pair)


@router.put("/admin/cc-pair/{cc_pair_id}/status", tags=PUBLIC_API_TAGS)
def update_cc_pair_status(
    cc_pair_id: int,
    status_update_request: CCStatusUpdateRequest,
    user: User = Depends(
        require_permission(Permission.MANAGE_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> JSONResponse:
    """This method returns nearly immediately. It simply sets some signals and
    optimistically assumes any running background processes will clean themselves up.
    This is done to improve the perceived end user experience.

    Returns HTTPStatus.OK if everything finished.
    """
    tenant_id = get_current_tenant_id()

    cc_pair = get_connector_credential_pair_from_id_for_user(
        cc_pair_id=cc_pair_id,
        db_session=db_session,
        user=user,
        access_level=CCPairAccessLevel.OPERATE,
    )

    if not cc_pair:
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "Connection not found for current user's permissions",
        )

    # Pause/resume only. Accepting DELETING here would let an Operator delete via the
    # operate gate, bypassing the Editor-only /deletion-attempt route.
    if status_update_request.status not in (
        ConnectorCredentialPairStatus.ACTIVE,
        ConnectorCredentialPairStatus.PAUSED,
    ):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Connector status can only be set to ACTIVE or PAUSED.",
        )

    # A deleting pair no longer counts toward the playground's connector cap,
    # so resuming it takes a slot again. The lock is held until the commit.
    connector_cap = playground_cap(UsageType.CONNECTORS, tenant_id)
    if (
        connector_cap is not None
        and cc_pair.status == ConnectorCredentialPairStatus.DELETING
        and counts_as_connector(cc_pair.connector.source, cc_pair.processing_mode)
    ):
        try:
            reserve_connector_slot__no_commit(db_session, connector_cap)
        except UsageLimitExceededError as e:
            refuse_usage(UsageType.CONNECTORS, e, tenant_id)

    # Before the pair's row lock: this waits for the sync's writes in flight,
    # and those can wait on rows whose writers need the pair's row. A lock,
    # not yet the cancel: a dispatch that holds its key share lock on the pair
    # waits on an updated attempt row, while this request waits on that lock.
    locked_doc_sync_attempt_id = (
        lock_open_doc_permission_sync_attempt__no_commit(cc_pair_id, db_session)
        if status_update_request.status == ConnectorCredentialPairStatus.PAUSED
        else None
    )

    # Held through the status commit. Attempt creation takes the same lock,
    # so an attempt created before the pause is in the select below, and a
    # creation after it sees PAUSED.
    lock_connector_credential_pair_row(db_session, cc_pair_id)

    redis_connector = RedisConnector(tenant_id, cc_pair_id)
    task_ids_to_revoke: list[str] = []
    if status_update_request.status == ConnectorCredentialPairStatus.PAUSED:
        # Before the stop signal: a doc permission sync that sees it waits on
        # the canceled row when it records its failure, then keeps the cancel.
        _cancel_permission_syncs_for_pause__no_commit(
            db_session, cc_pair_id, locked_doc_sync_attempt_id
        )
        redis_connector.stop.set_fence(True)

        active_attempts = get_unfinished_index_attempts_for_cc_pair(
            db_session, cc_pair_id
        )

        for attempt in active_attempts:
            try:
                task_id = _cancel_index_attempt__no_commit(
                    db_session, attempt, reason="Connector paused."
                )
                if task_id:
                    task_ids_to_revoke.append(task_id)
                logger.info(
                    "Requested cancellation for active indexing attempt %s due to connector pause: cc_pair=%s",
                    attempt.id,
                    cc_pair_id,
                )
            except Exception:
                logger.exception(
                    "Failed to request cancellation for indexing attempt %s", attempt.id
                )

    else:
        redis_connector.stop.set_fence(False)
        # A resumed DELETING pair leaves deletion; a later one waits anew.
        redis_connector.stop.clear_timeout()

    update_connector_credential_pair_from_id(
        db_session=db_session,
        cc_pair_id=cc_pair_id,
        status=status_update_request.status,
    )

    # A started prune exits on the stop signal. A queued one is dropped here,
    # under the row lock its generator takes to mark the start. The drop
    # commits the status with the canceled sync record.
    if (
        status_update_request.status == ConnectorCredentialPairStatus.PAUSED
        and (prune_payload := redis_connector.prune.payload)
        and prune_payload.started is None
    ):
        if prune_payload.celery_task_id:
            task_ids_to_revoke.append(prune_payload.celery_task_id)
        reset_prune_and_cancel_sync_record(redis_connector, db_session)

    db_session.commit()

    for task_id in task_ids_to_revoke:
        client_app.control.revoke(task_id)

    emit_audit_event(
        AuditAction.CC_PAIR_UPDATE,
        AuditOutcome.SUCCESS,
        actor=actor_from_user(user),
        resource_type="cc_pair",
        resource_id=cc_pair_id,
        extra={"status": status_update_request.status.value},
    )

    client_app.send_task(
        OnyxCeleryTask.CHECK_FOR_INDEXING,
        kwargs={"tenant_id": tenant_id},
        priority=OnyxCeleryPriority.HIGH,
        expires=CHECK_FOR_INDEXING_EXPIRES_SECONDS,
    )

    return JSONResponse(
        status_code=HTTPStatus.OK, content={"message": str(HTTPStatus.OK)}
    )


@router.put("/admin/cc-pair/{cc_pair_id}/name")
def update_cc_pair_name(
    cc_pair_id: int,
    new_name: str,
    user: User = Depends(
        require_permission(Permission.MANAGE_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> StatusResponse[int]:
    cc_pair = get_connector_credential_pair_from_id_for_user(
        cc_pair_id=cc_pair_id,
        db_session=db_session,
        user=user,
        access_level=CCPairAccessLevel.OPERATE,
    )
    if not cc_pair:
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "CC Pair not found for current user's permissions",
        )

    try:
        cc_pair.name = new_name
        db_session.commit()
        return StatusResponse(
            success=True, message="Name updated successfully", data=cc_pair_id
        )
    except IntegrityError:
        db_session.rollback()
        raise OnyxError(
            OnyxErrorCode.CONFLICT, f"Could not rename cc-pair {cc_pair_id}."
        )


@router.put("/admin/cc-pair/{cc_pair_id}/property")
def update_cc_pair_property(
    cc_pair_id: int,
    update_request: CCPropertyUpdateRequest,  # in seconds
    user: User = Depends(
        require_permission(Permission.MANAGE_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> StatusResponse[int]:
    cc_pair = get_connector_credential_pair_from_id_for_user(
        cc_pair_id=cc_pair_id,
        db_session=db_session,
        user=user,
        access_level=CCPairAccessLevel.OPERATE,
    )
    if not cc_pair:
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "CC Pair not found for current user's permissions",
        )

    # GATE 2 on every pair on this connector: refresh_freq and prune_freq live on the
    # shared Connector row. No empty guard — empty is the right side to fail on here
    if not verify_user_can_manage_all_cc_pairs(
        get_cc_pair_ids_for_connector(db_session, cc_pair.connector_id),
        db_session,
        user,
        CCPairAccessLevel.OPERATE,
    ):
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "This setting is shared across all connections on this connector.",
        )

    # Can we centralize logic for updating connector properties
    # so that we don't need to manually validate everywhere?
    if update_request.name == "refresh_frequency":
        cc_pair.connector.refresh_freq = int(update_request.value)
        cc_pair.connector.validate_refresh_freq()
        db_session.commit()

        msg = "Refresh frequency updated successfully"
    elif update_request.name == "pruning_frequency":
        cc_pair.connector.prune_freq = int(update_request.value)
        cc_pair.connector.validate_prune_freq()
        db_session.commit()

        msg = "Pruning frequency updated successfully"
    elif update_request.name == "check_frequency":
        if not has_named_capability_checks(cc_pair.connector.source):
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "This connector's source has no checks to schedule.",
            )
        # Blank clears the schedule: the checks then run only on request.
        set_connector_check_frequency(
            db_session,
            cc_pair.connector,
            int(update_request.value) if update_request.value else None,
        )

        msg = "Check frequency updated successfully"
    else:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"Property name {update_request.name} is not valid.",
        )

    return StatusResponse(success=True, message=msg, data=cc_pair_id)


@router.post("/admin/cc-pair/{cc_pair_id}/release-indexing-hold")
def release_indexing_hold(
    cc_pair_id: int,
    user: User = Depends(
        require_permission(Permission.MANAGE_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> StatusResponse[int]:
    """Starts the pair's first index attempt despite the hold its connector
    checks put on it. A check run started after this holds again."""
    tenant_id = get_current_tenant_id()
    cc_pair = get_connector_credential_pair_from_id_for_user(
        cc_pair_id=cc_pair_id,
        db_session=db_session,
        user=user,
        access_level=CCPairAccessLevel.OPERATE,
    )
    if not cc_pair:
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "CC Pair not found for current user's permissions",
        )
    if get_first_indexing_hold(db_session, cc_pair) is None:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, "Indexing is not held.")
    stamp_indexing_hold_release(db_session, cc_pair)
    emit_audit_event(
        AuditAction.CC_PAIR_UPDATE,
        AuditOutcome.SUCCESS,
        actor=actor_from_user(user),
        resource_type="cc_pair",
        resource_id=cc_pair_id,
        extra={"indexing_hold": "released"},
    )
    # The indexing beat would dispatch the waiting attempt within its interval.
    # Firing it now starts sooner. The release is saved, so a failed kick only
    # logs and the beat picks it up.
    try:
        client_app.send_task(
            OnyxCeleryTask.CHECK_FOR_INDEXING,
            kwargs={"tenant_id": tenant_id},
            priority=OnyxCeleryPriority.HIGH,
            expires=CHECK_FOR_INDEXING_EXPIRES_SECONDS,
        )
    except Exception:
        logger.exception(
            "Could not kick off indexing after a hold release: cc_pair=%s", cc_pair_id
        )
    return StatusResponse(
        success=True, message="Indexing hold released", data=cc_pair_id
    )


@router.get("/admin/cc-pair/{cc_pair_id}/last_pruned")
def get_cc_pair_last_pruned(
    cc_pair_id: int,
    user: User = Depends(
        require_permission(Permission.READ_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> datetime | None:
    cc_pair = _get_readable_cc_pair_or_raise(cc_pair_id, db_session, user)
    return cc_pair.last_pruned


@router.post("/admin/cc-pair/{cc_pair_id}/prune", tags=PUBLIC_API_TAGS)
def prune_cc_pair(
    cc_pair_id: int,
    user: User = Depends(
        require_permission(Permission.MANAGE_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> StatusResponse[list[int]]:
    """Triggers pruning on a particular cc_pair immediately"""
    tenant_id = get_current_tenant_id()

    cc_pair = get_connector_credential_pair_from_id_for_user(
        cc_pair_id=cc_pair_id,
        db_session=db_session,
        user=user,
        access_level=CCPairAccessLevel.OPERATE,
    )
    if not cc_pair:
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "Connection not found for current user's permissions",
        )

    # The generator drops a prune for a paused pair, so refuse it here.
    if cc_pair.status == ConnectorCredentialPairStatus.PAUSED:
        raise OnyxError(
            OnyxErrorCode.CONFLICT,
            "The connector is paused. Resume it to prune.",
        )

    # no-direct-redis: allow client for a Celery task helper
    r = get_redis_client()

    redis_connector = RedisConnector(tenant_id, cc_pair_id)
    if redis_connector.prune.fenced:
        raise OnyxError(
            OnyxErrorCode.CONFLICT,
            "Pruning task already in progress.",
        )

    logger.info(
        "Pruning cc_pair: cc_pair=%s connector=%s credential=%s %s connector.",
        cc_pair_id,
        cc_pair.connector_id,
        cc_pair.credential_id,
        cc_pair.connector.name,
    )
    request_prune__no_commit(db_session, cc_pair.id)
    db_session.commit()

    payload_id = try_creating_prune_generator_task(
        client_app, cc_pair, db_session, r, tenant_id
    )
    if not payload_id:
        return StatusResponse(success=True, message="Pruning request queued.")

    logger.info("Pruning queued: cc_pair=%s id=%s", cc_pair.id, payload_id)

    return StatusResponse(
        success=True,
        message="Successfully created the pruning task.",
    )


@router.get("/admin/cc-pair/{cc_pair_id}/get-docs-sync-status")
def get_docs_sync_status(
    cc_pair_id: int,
    user: User = Depends(
        require_permission(Permission.READ_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> list[DocumentSyncStatus]:
    _get_readable_cc_pair_or_raise(cc_pair_id, db_session, user)

    all_docs_for_cc_pair = get_documents_for_cc_pair(
        db_session=db_session,
        cc_pair_id=cc_pair_id,
    )
    return [DocumentSyncStatus.from_model(doc) for doc in all_docs_for_cc_pair]


@router.get("/admin/cc-pair/{cc_pair_id}/errors", tags=PUBLIC_API_TAGS)
def get_cc_pair_indexing_errors(
    cc_pair_id: int,
    include_resolved: bool = Query(False),
    page_num: int = Query(0, ge=0),
    page_size: int = Query(10, ge=1, le=100),
    index_attempt_id: int | None = Query(None),
    q: str | None = Query(None, max_length=200),
    order: IndexAttemptErrorOrder = IndexAttemptErrorOrder.TIME,
    user: User = Depends(
        require_permission(Permission.READ_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> PaginatedReturn[IndexAttemptErrorPydantic]:
    """Gives back all errors for a given CC Pair. Allows pagination based on page and page_size params.

    Args:
        cc_pair_id: ID of the connector-credential pair to get errors for
        include_resolved: Whether to include resolved errors in the results
        page_num: Page number for pagination, starting at 0
        page_size: Number of errors to return per page
        index_attempt_id: Keeps only the errors of this attempt
        q: Keeps only errors whose message or document id contains this text
        order: ``time`` lists newest first. ``state`` lists open errors, then
            errors resolved without retry, then closed errors, each newest first
        user: Current user; must be able to read this CC pair
        db_session: Database session

    Returns:
        Paginated list of indexing errors for the CC pair.
    """
    _get_readable_cc_pair_or_raise(cc_pair_id, db_session, user)
    query = (q or "").strip() or None

    total_count = count_index_attempt_errors_for_cc_pair(
        db_session=db_session,
        cc_pair_id=cc_pair_id,
        unresolved_only=not include_resolved,
        index_attempt_id=index_attempt_id,
        query=query,
    )

    index_attempt_errors = get_index_attempt_errors_with_document_names_for_cc_pair(
        db_session=db_session,
        cc_pair_id=cc_pair_id,
        unresolved_only=not include_resolved,
        page=page_num,
        page_size=page_size,
        index_attempt_id=index_attempt_id,
        query=query,
        order=order,
    )
    return PaginatedReturn(
        items=[
            IndexAttemptErrorPydantic.from_model(error, document_name=name)
            for error, name in index_attempt_errors
        ],
        total_items=total_count,
    )


@router.get("/admin/cc-pair/{cc_pair_id}/document-types")
def get_cc_pair_document_types(
    cc_pair_id: int,
    user: User = Depends(
        require_permission(Permission.READ_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> CCPairDocumentTypeBreakdown:
    """Indexed documents per source MIME type. A separate route, because the
    count reads every document of the pair and the detail page must load fast."""
    cc_pair = get_readable_connector_credential_pair_for_user(
        cc_pair_id, db_session, user
    )
    if cc_pair is None:
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "CC Pair not found for current user permissions",
        )
    return get_document_type_breakdown_for_cc_pair(
        db_session, cc_pair.connector_id, cc_pair.credential_id
    )


@router.post("/admin/cc-pair/{cc_pair_id}/errors/resolve")
def resolve_cc_pair_indexing_errors(
    cc_pair_id: int,
    request: IndexAttemptErrorsResolveRequest,
    user: User = Depends(
        require_permission(Permission.MANAGE_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> IndexAttemptErrorsResolveResponse:
    """Resolves the pair's chosen open errors without retry and returns how
    many it resolved. The errors leave the open list, and a Retry still takes
    them. Takes the run resolve's permissions."""
    _get_operated_cc_pair_or_raise(cc_pair_id, db_session, user)
    resolved_ids = resolve_errors_without_retry__no_commit(
        db_session, cc_pair_id, set(request.error_ids)
    )
    db_session.commit()
    emit_audit_event(
        AuditAction.CC_PAIR_UPDATE,
        AuditOutcome.SUCCESS,
        actor=actor_from_user(user),
        resource_type="cc_pair",
        resource_id=cc_pair_id,
        extra={"resolved_error_ids": resolved_ids},
    )
    return IndexAttemptErrorsResolveResponse(resolved_count=len(resolved_ids))


def authorize_pairing(
    metadata: ConnectorCredentialPairMetadata, user: User, db_session: Session
) -> dict[int, ConnectorManageRole]:
    """Runs the GATE 2 scope check for a new pair's manage groups, and returns
    them. Shared by every path that pairs a connector with a credential. The
    access-type rules are ``validate_pairing_access``."""

    # GATE 2 write authorization (see assert_within_scope).
    #
    # A permission-synced connector carrying no groups is exempt: its ACLs are
    # mirrored from the source, so it cannot surface a document to anyone who
    # could not already read it there. There is no reach for a group to bound,
    # and requiring one would attach a group that does not affect access at all.
    # Groups may still be supplied to scope who may *manage* it, and those are
    # checked normally below.
    manage_access = metadata.manage_roles_by_group()
    is_groupless_perm_sync = metadata.access_type.is_perm_synced() and not manage_access
    if not is_groupless_perm_sync:
        assert_within_scope(
            user,
            db_session,
            permission=Permission.MANAGE_CONNECTORS,
            current_group_ids=[],
            requested_group_ids=manage_access.keys(),
            is_non_public=metadata.access_type != AccessType.PUBLIC,
        )
    return manage_access


@router.put(
    "/connector/{connector_id}/credential/{credential_id}", tags=PUBLIC_API_TAGS
)
def associate_credential_to_connector(
    connector_id: int,
    credential_id: int,
    metadata: ConnectorCredentialPairMetadata,
    user: User = Depends(
        require_permission(Permission.MANAGE_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
    tenant_id: str = Depends(get_current_tenant_id),
) -> StatusResponse[int]:
    """NOTE(rkuo): internally discussed and the consensus is this endpoint
    and create_connector_with_mock_credential should be combined.

    The intent of this endpoint is to handle connectors that actually need credentials.
    """

    manage_access = authorize_pairing(metadata, user, db_session)

    # GATE 2 on the connector: it carries no creator or groups, so its pairs are what
    # says who may edit it. Empty means nobody owns it yet (create-then-associate)
    existing_cc_pair_ids = get_cc_pair_ids_for_connector(db_session, connector_id)
    if existing_cc_pair_ids and not verify_user_can_manage_all_cc_pairs(
        existing_cc_pair_ids, db_session, user, CCPairAccessLevel.EDIT
    ):
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "Connection not found for current user's permissions",
        )

    # GATE 2 on the credential: validate_ccpair_for_user builds and probes the
    # connector, so ownership has to be settled before it runs.
    if fetch_credential_by_id_for_user(credential_id, user, db_session) is None:
        raise OnyxError(
            OnyxErrorCode.CREDENTIAL_NOT_FOUND,
            f"Credential {credential_id} does not exist or does not belong to user",
        )

    # After GATE 2: the access rules name the connector's source in their
    # errors, so only a user who may edit the connector reaches them.
    connector = fetch_connector_by_id(connector_id, db_session)
    if connector is None:
        raise OnyxError(
            OnyxErrorCode.CONNECTOR_NOT_FOUND,
            f"Connector {connector_id} does not exist",
        )
    if is_template(connector):
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, TEMPLATE_PAIRING_REFUSAL)
    validate_pairing_access(
        db_session,
        user=user,
        source=connector.source,
        access_type=metadata.access_type,
        data_access_group_ids=metadata.data_access,
    )
    try:
        validate_search_time_check(
            db_session,
            # The pairing leaves the stored integration as it is; it was
            # checked against its manager when it was set.
            user=None,
            source=connector.source,
            access_type=metadata.access_type,
            search_time_check=connector.search_time_check,
            integration_id=connector.integration_id,
        )
    except ValueError as e:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, str(e)) from e

    # Validation claims the pairing's report row, so a duplicate request must
    # stop before it: it would replace the live pair's report and fence out its
    # run. The add below still answers a concurrent duplicate.
    if (
        get_connector_credential_pair(db_session, connector_id, credential_id)
        is not None
    ):
        raise OnyxError(
            OnyxErrorCode.CONFLICT,
            f"Connector {connector_id} is already associated with credential "
            f"{credential_id}.",
        )

    # On the playground, the pair is the connector that counts, so the cap
    # applies here too, before anything is written.
    connector = fetch_connector_by_id(connector_id, db_session)
    if connector is not None:
        check_connector_cap(
            db_session, tenant_id, connector.source, metadata.processing_mode
        )
    try:
        validate_ccpair_for_user(
            connector_id,
            credential_id,
            metadata.access_type,
            db_session,
            user=user,
        )

        response = add_credential_to_connector(
            db_session=db_session,
            user=user,
            connector_id=connector_id,
            credential_id=credential_id,
            cc_pair_name=metadata.name,
            access_type=metadata.access_type,
            auto_sync_options=metadata.auto_sync_options,
            manage_access=manage_access,
            data_access_group_ids=metadata.data_access,
            processing_mode=metadata.processing_mode,
            connector_cap=playground_cap(UsageType.CONNECTORS, tenant_id),
        )

        if not response.success:
            # The pair already exists. This used to answer 200 with success in
            # the body and the *connector* id in data, so a caller checking the
            # status stored the wrong id and reported a no-op as a success.
            raise OnyxError(OnyxErrorCode.CONFLICT, response.message)

        # Tenant-work-gating lifecycle hook: keep new-tenant latency to
        # seconds instead of one full-fanout interval.
        maybe_mark_tenant_active(tenant_id, caller="cc_pair_lifecycle")

        client_app.send_task(
            OnyxCeleryTask.CHECK_FOR_INDEXING,
            priority=OnyxCeleryPriority.HIGH,
            kwargs={"tenant_id": tenant_id},
            expires=CHECK_FOR_INDEXING_EXPIRES_SECONDS,
        )

        logger.info(
            "associate_credential_to_connector - running check_for_indexing: cc_pair=%s",
            response.data,
        )

        emit_audit_event(
            AuditAction.CC_PAIR_CREATE,
            AuditOutcome.SUCCESS,
            actor=actor_from_user(user),
            resource_type="cc_pair",
            resource_id=response.data,
            extra={"connector_id": connector_id, "credential_id": credential_id},
        )
        return response
    except UsageLimitExceededError as e:
        refuse_usage(UsageType.CONNECTORS, e, tenant_id)
    except ValidationError as e:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Connector validation error: " + str(e),
        )
    except IntegrityError:
        # The connector is a separately owned object the caller created before
        # this call, so a failed association rolls back rather than deleting it.
        # The unique name constraint this once reported was dropped in
        # 76b60d407dfb, so a collision here is on (connector_id, credential_id).
        logger.exception("IntegrityError associating credential to connector")
        db_session.rollback()

        raise OnyxError(
            OnyxErrorCode.CONFLICT,
            f"Connector {connector_id} is already associated with credential "
            f"{credential_id}.",
        )

    except OnyxError:
        # Deliberate, already-classified failures must not be re-rendered as 500
        # by the catch-all below.
        raise
    except Exception as e:
        logger.exception("Unexpected error: %s", e)

        raise OnyxError(OnyxErrorCode.INTERNAL_ERROR, "Unexpected error")


@router.delete(
    "/connector/{connector_id}/credential/{credential_id}", tags=PUBLIC_API_TAGS
)
def dissociate_credential_from_connector(
    connector_id: int,
    credential_id: int,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> StatusResponse[int]:
    # Capture the cc_pair id before removal — remove_credential_from_connector
    # returns the connector_id (not the cc_pair id) in its StatusResponse.
    cc_pair = get_connector_credential_pair_for_user(
        db_session=db_session,
        connector_id=connector_id,
        credential_id=credential_id,
        user=user,
        access_level=CCPairAccessLevel.EDIT,
    )
    cc_pair_id = cc_pair.id if cc_pair else None

    result = remove_credential_from_connector(
        connector_id, credential_id, user, db_session
    )

    # Only emit when something was actually dissociated (a no-op returns
    # success=False without raising).
    if result.success:
        emit_audit_event(
            AuditAction.CC_PAIR_DELETE,
            AuditOutcome.SUCCESS,
            actor=actor_from_user(user),
            resource_type="cc_pair",
            resource_id=cc_pair_id,
            extra={"connector_id": connector_id, "credential_id": credential_id},
        )
    return result
