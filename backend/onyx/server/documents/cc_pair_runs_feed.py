"""One page of a run feed, as a pair's own feed and the fleet's both read it:
the rows, their API items, and the status counts the filter leaves alone."""

from sqlalchemy.orm import Session

from onyx.configs.constants import DocumentSource
from onyx.connectors.factory import identify_connector_class
from onyx.connectors.interfaces import Resolver
from onyx.connectors.models import InputType
from onyx.db.cc_pair_run_resolution import get_resolution_times
from onyx.db.cc_pair_runs import (
    count_cc_pair_runs_by_status_group,
    get_cc_pair_run_page,
    get_group_sync_error_counts,
    get_superseded_runs,
)
from onyx.db.cc_pair_runs_models import (
    CCPairRunFilter,
    CCPairRunPage,
    GroupSyncErrorCounts,
)
from onyx.db.enums import CCPairRunErrors, CCPairRunKind, CCPairRunStatusGroup
from onyx.db.index_attempt import (
    OpenErrorCounts,
    get_error_counts_for_index_attempts,
    get_open_error_counts_for_index_attempts,
)
from onyx.server.documents.models import (
    CCPairChecksRun,
    CCPairDocPermissionSyncRun,
    CCPairGroupSyncRun,
    CCPairIndexRun,
    CCPairPruneRun,
    CCPairRun,
    CCPairRunLevel,
    CCPairRunsResolveMatchingRequest,
    CheckRunSnapshot,
    DocPermissionSyncAttemptSnapshot,
    ExternalGroupSyncAttemptSnapshot,
    IndexAttemptSnapshot,
    PruneRunSnapshot,
    RunFeed,
)


def connector_supports_targeted_reindex(
    source: DocumentSource, input_type: InputType
) -> bool:
    try:
        return issubclass(identify_connector_class(source, input_type), Resolver)
    except Exception:
        return False


def run_item(
    kind: CCPairRunKind,
    run_id: int,
    page: CCPairRunPage,
    error_counts: dict[int, int],
    open_counts: dict[int, OpenErrorCounts],
    group_sync_error_counts: dict[int, GroupSyncErrorCounts],
) -> CCPairRun:
    match kind:
        case CCPairRunKind.INDEXING:
            attempt = page.index_attempts[run_id]
            open_errors = open_counts.get(run_id, OpenErrorCounts())
            return CCPairIndexRun(
                time_created=attempt.time_created,
                is_retry=attempt.targeted_reindex_job_id is not None,
                attempt=IndexAttemptSnapshot.from_index_attempt_db_model(
                    attempt,
                    error_count=error_counts.get(run_id, 0),
                    open_error_count=open_errors.total,
                    open_doc_error_count=open_errors.docs,
                ),
            )
        case CCPairRunKind.DOC_PERMISSION_SYNC:
            sync = page.doc_permission_syncs[run_id]
            return CCPairDocPermissionSyncRun(
                time_created=sync.time_created,
                attempt=DocPermissionSyncAttemptSnapshot.from_doc_permission_sync_attempt_db_model(
                    sync
                ),
            )
        case CCPairRunKind.GROUP_SYNC:
            group_sync = page.group_syncs[run_id]
            return CCPairGroupSyncRun(
                time_created=group_sync.time_created,
                attempt=ExternalGroupSyncAttemptSnapshot.from_external_group_sync_attempt_db_model(
                    group_sync,
                    group_sync_error_counts.get(run_id, GroupSyncErrorCounts()),
                ),
            )
        case CCPairRunKind.PRUNING:
            prune = page.prune_runs[run_id]
            return CCPairPruneRun(
                time_created=prune.sync_start_time,
                attempt=PruneRunSnapshot.from_sync_record(prune),
            )
        case CCPairRunKind.CHECKS:
            check_run = page.check_runs[run_id]
            return CCPairChecksRun(
                time_created=check_run.time_created,
                attempt=CheckRunSnapshot.from_check_run(check_run),
            )


def fetch_run_feed(
    db_session: Session,
    kinds: list[CCPairRunKind],
    run_filter: CCPairRunFilter,
    page_num: int,
    page_size: int,
    count_every_status: bool,
) -> RunFeed:
    """The page of runs of ``kinds`` under ``run_filter``, newest first. With
    ``count_every_status``, the status counts ignore the status filter."""
    page = get_cc_pair_run_page(
        db_session,
        kinds,
        run_filter,
        offset=page_num * page_size,
        limit=page_size,
    )
    error_counts = get_error_counts_for_index_attempts(
        db_session, list(page.index_attempts)
    )
    open_counts = get_open_error_counts_for_index_attempts(
        db_session, list(page.index_attempts)
    )
    group_sync_error_counts = get_group_sync_error_counts(
        db_session, list(page.group_syncs)
    )
    resolved_at = get_resolution_times(db_session, page.order)
    superseded = get_superseded_runs(db_session, run_filter, page.order)
    status_counts = count_cc_pair_runs_by_status_group(
        db_session, kinds, run_filter, with_status_filter=not count_every_status
    )
    groups = run_filter.status_groups
    return RunFeed(
        page=page,
        items=[
            run_item(
                kind, run_id, page, error_counts, open_counts, group_sync_error_counts
            ).model_copy(
                update={
                    "resolved_at": resolved_at.get((kind, run_id)),
                    "superseded": (kind, run_id) in superseded,
                }
            )
            for kind, run_id in page.order
        ],
        total_items=sum(
            count
            for group, count in status_counts.items()
            if groups is None or group in groups
        ),
        status_counts=status_counts,
    )


def open_level_filters(
    request: CCPairRunsResolveMatchingRequest,
    cc_pair_ids: list[int],
    source: DocumentSource | None,
    shared_sources: set[DocumentSource],
) -> list[CCPairRunFilter]:
    """The filters the activity panel lists the open runs of the requested
    level with, one per level. A request without a level covers them all; a
    run belongs to one level, so the filters never overlap."""
    levels = list(CCPairRunLevel) if request.level is None else [request.level]
    return [
        _open_level_filter(level, request, cc_pair_ids, source, shared_sources)
        for level in levels
    ]


def _open_level_filter(
    level: CCPairRunLevel,
    request: CCPairRunsResolveMatchingRequest,
    cc_pair_ids: list[int],
    source: DocumentSource | None,
    shared_sources: set[DocumentSource],
) -> CCPairRunFilter:
    query = (request.q or "").strip() or None
    if level is CCPairRunLevel.FAILURES:
        status_groups = {CCPairRunStatusGroup.FAILED}
        errors = None
    else:
        status_groups = {
            CCPairRunStatusGroup.RUNNING,
            CCPairRunStatusGroup.SUCCEEDED,
            CCPairRunStatusGroup.CANCELED,
        }
        errors = CCPairRunErrors.UNRESOLVED
    if request.status_groups is not None:
        status_groups &= set(request.status_groups)
    # A search lists superseded runs too, so they resolve with the rest.
    superseded = None if query else False
    return CCPairRunFilter(
        cc_pair_ids=cc_pair_ids,
        source=source,
        shared_sources=shared_sources,
        since=request.since,
        until=request.until,
        error_query=query,
        status_groups=status_groups,
        errors=errors,
        superseded=superseded,
        resolved=False,
    )
