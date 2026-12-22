"""The indexing status page's fleet-wide reads: every pair the caller can read
as one population, where the pair routes in cc_pair.py read one pair."""

from collections import Counter
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from onyx.auth.permission_projection import cc_pair_permissions
from onyx.auth.permissions import (
    has_global_permission,
    has_permission,
    require_permission,
)
from onyx.auth.scoped_permissions import get_visible_user_group_ids
from onyx.configs.constants import DEFAULT_CC_PAIR_ID, DocumentSource
from onyx.connectors.capability_checks.indexing_hold import get_first_indexing_hold
from onyx.connectors.capability_checks.indexing_hold_models import IndexingHold
from onyx.db.cc_pair_runs import (
    count_matching_runs,
    count_pairs_indexing,
    count_runs_by_pair,
    resolve_matching_runs__no_commit,
)
from onyx.db.cc_pair_runs_models import CCPairRunFilter, CCPairRunPage
from onyx.db.connector_credential_pair import (
    CCPairAccessLevel,
    get_connector_credential_pair_from_id,
    get_connector_credential_pairs_for_user,
    get_data_access_group_names_for_cc_pairs,
    get_managed_cc_pair_ids,
)
from onyx.db.document import get_document_counts_for_cc_pairs
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import (
    AccessType,
    CCPairRunErrors,
    CCPairRunKind,
    CCPairRunStatusGroup,
    ConnectorCredentialPairStatus,
    IndexingStatus,
    Permission,
    PermissionAuthority,
)
from onyx.db.federated import fetch_all_federated_connectors
from onyx.db.index_attempt import (
    OpenErrorCounts,
    get_error_counts_for_index_attempts,
    get_latest_index_attempts,
    get_open_error_counts_for_index_attempts,
    get_queue_positions,
)
from onyx.db.models import ConnectorCredentialPair, IndexAttempt, User
from onyx.db.permission_sync_attempt import (
    SyncHealthState,
    get_sync_health_by_pair,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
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
from onyx.server.documents.models import (
    CC_PAIR_RUN_BATCH_MAX,
    CCPairRef,
    CCPairRunLevel,
    CCPairRunsResolvableCountResponse,
    CCPairRunsResolveMatchingRequest,
    CCPairRunsResolveMatchingResponse,
    CCPairThroughputWindow,
    ConnectorCredentialPairIdentifier,
    ConnectorSyncState,
    IndexAttemptSnapshot,
    IndexingConnectorRow,
    IndexingConnectorsResponse,
    IndexingConnectorStatus,
    IndexingOverviewResponse,
    IndexingRun,
    IndexingRunsResponse,
)
from onyx.server.federated.models import FederatedConnectorStatus
from onyx.utils.audit import (
    AuditAction,
    AuditOutcome,
    actor_from_user,
    emit_audit_event,
)
from onyx.utils.variable_functionality import fetch_ee_implementation_or_noop

router = APIRouter(prefix="/manage/admin/index-monitoring")

_CONNECTORS_MAX_PAGE_SIZE = 100
_RUNS_MAX_PAGE_SIZE = 50
_SEARCH_MAX_LENGTH = 200

# The list's sort rank per bucket. Running pairs share the top rank, and open
# errors take rank 3 unless the pair runs or failed.
_STATUS_RANK: dict[IndexingConnectorStatus, int] = {
    IndexingConnectorStatus.INDEXING: 1,
    IndexingConnectorStatus.SYNCING: 1,
    IndexingConnectorStatus.FAILED: 2,
    IndexingConnectorStatus.DELETING: 4,
    IndexingConnectorStatus.SCHEDULED: 5,
    IndexingConnectorStatus.INDEXED: 6,
    IndexingConnectorStatus.PAUSED: 7,
}
_OPEN_ERRORS_RANK: int = 3
_OPEN_ERROR_RUN_KINDS: list[CCPairRunKind] = [
    CCPairRunKind.PRUNING,
    CCPairRunKind.CHECKS,
    CCPairRunKind.DOC_PERMISSION_SYNC,
    CCPairRunKind.GROUP_SYNC,
]


def _readable_cc_pairs(
    db_session: Session, user: User, cc_pair_ids: list[int] | None = None
) -> dict[int, ConnectorCredentialPair]:
    """Every pair the caller can read, by id, narrowed to ``cc_pair_ids`` when
    it lists any. Neither access level contains the other for a scoped manager,
    so both are read. An admin reads all at once."""
    levels = (
        [CCPairAccessLevel.READ]
        if has_global_permission(user, Permission.MANAGE_CONNECTORS)
        else [CCPairAccessLevel.READ, CCPairAccessLevel.OPERATE]
    )
    pairs: dict[int, ConnectorCredentialPair] = {}
    for level in levels:
        # An id the caller cannot read drops out, the same as an unknown one.
        for cc_pair in get_connector_credential_pairs_for_user(
            db_session,
            user,
            level,
            ids=cc_pair_ids,
            eager_load_connector=True,
            eager_load_credential=True,
            eager_load_user=True,
            defer_connector_config=True,
            eager_load_creator=True,
        ):
            # The ingestion API's pair, which the status page never lists.
            if cc_pair.id == DEFAULT_CC_PAIR_ID:
                continue
            pairs[cc_pair.id] = cc_pair
    return pairs


def _managed_ids(
    db_session: Session,
    user: User,
    cc_pair_ids: set[int],
    level: CCPairAccessLevel,
    is_connectors_admin: bool,
) -> set[int]:
    """The pairs among ``cc_pair_ids`` the caller holds ``level`` on. An admin holds every level."""
    if is_connectors_admin:
        return cc_pair_ids
    return get_managed_cc_pair_ids(cc_pair_ids, db_session, user, level)


def _latest_index_attempts(db_session: Session) -> dict[int, IndexAttempt]:
    """Each pair's newest index attempt under the current search settings, by
    pair id. A backfill is the pair's current run while it goes, so it counts."""
    return {
        attempt.connector_credential_pair_id: attempt
        for attempt in get_latest_index_attempts(
            False, db_session, ignore_backfill=False
        )
    }


def _docs_indexed_by_pair(
    db_session: Session, pairs: dict[int, ConnectorCredentialPair]
) -> dict[int, int]:
    """Indexed documents per pair id, counted for these pairs only."""
    counts = {
        (connector_id, credential_id): count
        for connector_id, credential_id, count in get_document_counts_for_cc_pairs(
            db_session,
            [
                ConnectorCredentialPairIdentifier(
                    connector_id=cc_pair.connector_id,
                    credential_id=cc_pair.credential_id,
                )
                for cc_pair in pairs.values()
            ],
        )
    }
    return {
        cc_pair_id: counts.get((cc_pair.connector_id, cc_pair.credential_id), 0)
        for cc_pair_id, cc_pair in pairs.items()
    }


@router.get("/overview")
def get_indexing_overview(
    window: CCPairThroughputWindow = Query(CCPairThroughputWindow.HOURS_1),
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
) -> IndexingOverviewResponse:
    """The overview card's figures and throughput over the readable pairs."""
    # All time over every readable pair would load every attempt kept.
    if window == CCPairThroughputWindow.ALL:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, "The overview has no all-time window."
        )
    pairs = _readable_cc_pairs(db_session, user)
    throughput = throughput_of(db_session, list(pairs), window, bins, tz_offset_minutes)
    return IndexingOverviewResponse(
        indexing_connectors=count_pairs_indexing(db_session, list(pairs)),
        active_connectors=sum(
            1 for cc_pair in pairs.values() if cc_pair.status.is_active()
        ),
        paused_connectors=sum(
            1
            for cc_pair in pairs.values()
            if cc_pair.status == ConnectorCredentialPairStatus.PAUSED
        ),
        recent_docs_indexed=sum(throughput.docs_indexed),
        total_docs_indexed=sum(_docs_indexed_by_pair(db_session, pairs).values()),
        throughput=throughput,
    )


def _connector_status(
    cc_pair: ConnectorCredentialPair,
    latest: IndexAttempt | None,
    *,
    indexing_hold: IndexingHold | None = None,
    permission_sync_state: SyncHealthState | None = None,
    group_sync_state: SyncHealthState | None = None,
) -> IndexingConnectorStatus:
    """The pair's bucket, following the unified connector status priority:
    Deleting > Paused > Hard-stop Failed (Invalid / failed pre-index check hold)
    > Live Indexing > Runtime Failed (repeated indexing, failed initial index,
    or initial/repeated permission/group sync failure) > Indexed (ACTIVE) > Scheduled."""
    if cc_pair.status == ConnectorCredentialPairStatus.DELETING:
        return IndexingConnectorStatus.DELETING
    if cc_pair.status == ConnectorCredentialPairStatus.PAUSED:
        return IndexingConnectorStatus.PAUSED
    if cc_pair.status == ConnectorCredentialPairStatus.INVALID:
        return IndexingConnectorStatus.FAILED
    if indexing_hold is not None and indexing_hold.reason != "checks_running":
        return IndexingConnectorStatus.FAILED
    if latest is not None and latest.status == IndexingStatus.IN_PROGRESS:
        return IndexingConnectorStatus.INDEXING
    if cc_pair.in_repeated_error_state:
        return IndexingConnectorStatus.FAILED
    if (
        cc_pair.status
        in (
            ConnectorCredentialPairStatus.SCHEDULED,
            ConnectorCredentialPairStatus.INITIAL_INDEXING,
        )
        and latest is not None
        and latest.status == IndexingStatus.FAILED
    ):
        return IndexingConnectorStatus.FAILED
    if (
        permission_sync_state == "failed_repeated"
        or group_sync_state == "failed_repeated"
    ):
        return IndexingConnectorStatus.FAILED
    if cc_pair.status == ConnectorCredentialPairStatus.ACTIVE:
        return IndexingConnectorStatus.INDEXED
    return IndexingConnectorStatus.SCHEDULED


def _rank(status: IndexingConnectorStatus, open_error_count: int) -> int:
    """Open errors lift a pair to the open-errors rank, never below a running or failed one."""
    rank = _STATUS_RANK[status]
    return min(rank, _OPEN_ERRORS_RANK) if open_error_count > 0 else rank


def _open_error_counts(
    db_session: Session,
    latest: dict[int, IndexAttempt],
    cc_pairs: list[ConnectorCredentialPair],
) -> dict[int, tuple[OpenErrorCounts, int]]:
    """Per pair, its latest attempt's open errors and the row's total, which
    adds the prune and check runs the activity panel lists as open."""
    attempt_counts = get_open_error_counts_for_index_attempts(
        db_session,
        [latest[cc_pair.id].id for cc_pair in cc_pairs if cc_pair.id in latest],
    )
    shared_sources = _shared_group_sync_sources()
    filters = open_level_filters(
        CCPairRunsResolveMatchingRequest(),
        [cc_pair.id for cc_pair in cc_pairs],
        None,
        shared_sources,
    )
    open_runs = count_runs_by_pair(db_session, _OPEN_ERROR_RUN_KINDS, filters)
    shared_group_extra: dict[int, int] = {}
    perm_shared_pairs = [
        cc_pair
        for cc_pair in cc_pairs
        if cc_pair.access_type.is_perm_synced()
        and cc_pair.connector.source in shared_sources
    ]
    if perm_shared_pairs:
        group_runs = count_runs_by_pair(
            db_session, [CCPairRunKind.GROUP_SYNC], filters
        )
        pair_source = {cc_pair.id: cc_pair.connector.source for cc_pair in cc_pairs}
        source_totals: dict[DocumentSource, int] = {}
        for pair_id, run_count in group_runs.items():
            src = pair_source.get(pair_id)
            if src is not None and src in shared_sources:
                source_totals[src] = source_totals.get(src, 0) + run_count
        for cc_pair in perm_shared_pairs:
            total_for_source = source_totals.get(cc_pair.connector.source, 0)
            missing = total_for_source - group_runs[cc_pair.id]
            if missing > 0:
                shared_group_extra[cc_pair.id] = missing
    counts: dict[int, tuple[OpenErrorCounts, int]] = {}
    for cc_pair in cc_pairs:
        attempt = latest.get(cc_pair.id)
        open_errors = (
            OpenErrorCounts()
            if attempt is None
            else attempt_counts.get(attempt.id, OpenErrorCounts())
        )
        counts[cc_pair.id] = (
            open_errors,
            open_errors.total
            + open_runs[cc_pair.id]
            + shared_group_extra.get(cc_pair.id, 0),
        )
    return counts


def _federated_rows(
    db_session: Session, query: str | None
) -> list[FederatedConnectorStatus]:
    rows = [
        FederatedConnectorStatus(
            id=federated.id,
            source=federated.source,
            name=federated.source.replace("_", " ").title(),
        )
        for federated in fetch_all_federated_connectors(db_session)
    ]
    if query is None:
        return rows
    return [row for row in rows if query in row.name.lower()]


@router.get("/connectors")
def get_indexing_connectors(
    page_num: int = Query(0, ge=0),
    page_size: int = Query(20, ge=1, le=_CONNECTORS_MAX_PAGE_SIZE),
    q: str | None = Query(None, max_length=_SEARCH_MAX_LENGTH),
    status: Annotated[list[IndexingConnectorStatus] | None, Query()] = None,
    user: User = Depends(
        require_permission(Permission.READ_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> IndexingConnectorsResponse:
    """The readable pairs page, sorted by rank, then name. ``q`` matches the
    name, and ``status`` keeps the pairs in any of its buckets."""
    pairs = _readable_cc_pairs(db_session, user)
    latest = _latest_index_attempts(db_session)
    shared_group_sources = _shared_group_sync_sources()
    doc_sync_states, group_sync_states = get_sync_health_by_pair(
        db_session, list(pairs.values()), shared_group_sources
    )
    indexing_holds: dict[int, IndexingHold] = {}
    for cc_pair_id, cc_pair in pairs.items():
        if (
            cc_pair.status
            not in (
                ConnectorCredentialPairStatus.DELETING,
                ConnectorCredentialPairStatus.PAUSED,
                ConnectorCredentialPairStatus.INVALID,
            )
            and latest.get(cc_pair_id) is None
        ):
            hold = get_first_indexing_hold(db_session, cc_pair)
            if hold is not None:
                # Overview only needs the hold reason; omit failed_checks so
                # read-only viewers never receive private check details.
                indexing_holds[cc_pair_id] = IndexingHold(
                    reason=hold.reason,
                    failed_checks=[],
                    index_attempt_id=None,
                )
    query = (q or "").strip().lower() or None
    statuses = {
        cc_pair_id: _connector_status(
            cc_pair,
            latest.get(cc_pair_id),
            indexing_hold=indexing_holds.get(cc_pair_id),
            permission_sync_state=doc_sync_states.get(cc_pair_id),
            group_sync_state=group_sync_states.get(cc_pair_id),
        )
        for cc_pair_id, cc_pair in pairs.items()
    }
    searched = [
        cc_pair
        for cc_pair in pairs.values()
        if query is None or query in cc_pair.name.lower()
    ]
    status_counts = dict.fromkeys(IndexingConnectorStatus, 0)
    for cc_pair in searched:
        status_counts[statuses[cc_pair.id]] += 1
    filtered = [
        cc_pair
        for cc_pair in searched
        if status is None or statuses[cc_pair.id] in status
    ]
    # Over every matching pair, not the page, since the open-errors rank sorts across pages.
    open_error_counts = _open_error_counts(db_session, latest, filtered)
    matching = sorted(
        filtered,
        # The id breaks name ties, so a page boundary splits same-named pairs the same way every request.
        key=lambda cc_pair: (
            _rank(statuses[cc_pair.id], open_error_counts[cc_pair.id][1]),
            cc_pair.name.lower(),
            cc_pair.id,
        ),
    )
    source_counts: Counter[DocumentSource] = Counter(
        cc_pair.connector.source for cc_pair in matching
    )
    page = matching[page_num * page_size : (page_num + 1) * page_size]

    is_connectors_admin = has_global_permission(user, Permission.MANAGE_CONNECTORS)
    page_ids = {cc_pair.id for cc_pair in page}
    operate_ids = _managed_ids(
        db_session, user, page_ids, CCPairAccessLevel.OPERATE, is_connectors_admin
    )
    edit_ids = _managed_ids(
        db_session, user, page_ids, CCPairAccessLevel.EDIT, is_connectors_admin
    )
    attempt_ids = [latest[cc_pair.id].id for cc_pair in page if cc_pair.id in latest]
    error_counts = get_error_counts_for_index_attempts(db_session, attempt_ids)
    group_names = get_data_access_group_names_for_cc_pairs(
        db_session,
        [
            cc_pair.id
            for cc_pair in page
            if cc_pair.access_type in AccessType.data_access_types()
        ],
        get_visible_user_group_ids(user, db_session),
    )
    docs_indexed = _docs_indexed_by_pair(
        db_session, {cc_pair.id: cc_pair for cc_pair in page}
    )
    queue_positions = get_queue_positions(db_session)

    def row(cc_pair: ConnectorCredentialPair) -> IndexingConnectorRow:
        attempt = latest.get(cc_pair.id)
        open_errors, open_error_count = open_error_counts[cc_pair.id]
        names = group_names.get(cc_pair.id, [])
        return IndexingConnectorRow(
            cc_pair_id=cc_pair.id,
            name=cc_pair.name,
            source=cc_pair.connector.source,
            access_type=cc_pair.access_type,
            cc_pair_status=cc_pair.status,
            status=statuses[cc_pair.id],
            creator_email=cc_pair.creator.email if cc_pair.creator else None,
            creator_name=cc_pair.creator.personal_name if cc_pair.creator else None,
            docs_indexed=docs_indexed[cc_pair.id],
            last_success=cc_pair.last_successful_index_time,
            latest_index_attempt=(
                None
                if attempt is None
                else IndexAttemptSnapshot.from_index_attempt_db_model(
                    attempt,
                    error_count=error_counts.get(attempt.id, 0),
                    open_error_count=open_errors.total,
                    open_doc_error_count=open_errors.docs,
                )
            ),
            open_error_count=open_error_count,
            group_count=len(names),
            group_names=names,
            queue_position=queue_positions.get(cc_pair.id),
            in_repeated_error_state=cc_pair.in_repeated_error_state,
            indexing_hold=indexing_holds.get(cc_pair.id),
            permission_sync_state=(
                ConnectorSyncState(doc_sync_states[cc_pair.id])
                if cc_pair.id in doc_sync_states
                else None
            ),
            group_sync_state=(
                ConnectorSyncState(group_sync_states[cc_pair.id])
                if cc_pair.id in group_sync_states
                else None
            ),
            permissions=cc_pair_permissions(
                can_operate=cc_pair.id in operate_ids,
                can_edit=cc_pair.id in edit_ids,
                is_connectors_admin=is_connectors_admin,
            ),
        )

    return IndexingConnectorsResponse(
        items=[row(cc_pair) for cc_pair in page],
        total_items=len(matching),
        status_counts=status_counts,
        source_counts=dict(source_counts),
        # A federated connector has no group to scope by, so only admins see it.
        federated_connectors=(
            _federated_rows(db_session, query)
            if is_connectors_admin and page_num == 0 and status is None
            else []
        ),
    )


def _shared_group_sync_sources() -> set[DocumentSource]:
    """The sources whose group sync covers every pair of the source at once."""
    sources: set[DocumentSource] = fetch_ee_implementation_or_noop(
        "onyx.external_permissions.sync_params",
        "get_all_cc_pair_agnostic_group_sync_sources",
        noop_return_value=set(),
    )()
    return sources


def _pair_of_run(
    db_session: Session,
    page: CCPairRunPage,
    pairs: dict[int, ConnectorCredentialPair],
    kind: CCPairRunKind,
    run_id: int,
) -> ConnectorCredentialPair:
    """The readable pair a run belongs to. A shared group sync logged against a
    pair the caller cannot read belongs to their lowest pair of that source."""
    match kind:
        case CCPairRunKind.INDEXING:
            cc_pair_id = page.index_attempts[run_id].connector_credential_pair_id
        case CCPairRunKind.DOC_PERMISSION_SYNC:
            cc_pair_id = page.doc_permission_syncs[run_id].connector_credential_pair_id
        case CCPairRunKind.GROUP_SYNC:
            cc_pair_id = page.group_syncs[run_id].connector_credential_pair_id
        case CCPairRunKind.PRUNING:
            cc_pair_id = page.prune_runs[run_id].entity_id
        case CCPairRunKind.CHECKS:
            check_run = page.check_runs[run_id]
            cc_pair_id = next(
                (
                    cc_pair.id
                    for cc_pair in pairs.values()
                    if cc_pair.credential_id == check_run.credential_id
                    and cc_pair.connector_id == check_run.connector_id
                ),
                None,
            )
    if cc_pair_id is not None and cc_pair_id in pairs:
        return pairs[cc_pair_id]
    recorder = (
        None
        if cc_pair_id is None or kind is not CCPairRunKind.GROUP_SYNC
        else get_connector_credential_pair_from_id(db_session, cc_pair_id)
    )
    sibling = (
        None
        if recorder is None
        else min(
            (
                cc_pair
                for cc_pair in pairs.values()
                if cc_pair.connector.source == recorder.connector.source
            ),
            key=lambda cc_pair: cc_pair.id,
            default=None,
        )
    )
    if sibling is None:
        raise ValueError(f"{kind.value} run {run_id} names no readable pair")
    return sibling


def _operated_open_levels(
    db_session: Session, user: User, request: CCPairRunsResolveMatchingRequest
) -> tuple[list[CCPairRunKind], list[CCPairRunFilter]] | None:
    """The run kinds and the per-level filters of the open runs the request
    names on the pairs the caller operates, or None when they operate none."""
    pairs = _readable_cc_pairs(db_session, user, request.cc_pair_ids)
    operate_ids = _managed_ids(
        db_session,
        user,
        set(pairs),
        CCPairAccessLevel.OPERATE,
        has_global_permission(user, Permission.MANAGE_CONNECTORS),
    )
    if not operate_ids:
        return None
    operated_sources = {
        pairs[cc_pair_id].connector.source for cc_pair_id in operate_ids
    }
    run_filters = open_level_filters(
        request,
        sorted(operate_ids),
        None,
        _shared_group_sync_sources() & operated_sources,
    )
    kinds = [
        kind for kind in CCPairRunKind if request.kinds is None or kind in request.kinds
    ]
    return kinds, run_filters


@router.get("/runs/resolvable-count")
def get_resolvable_indexing_runs_count(
    level: CCPairRunLevel | None = Query(None),
    q: str | None = Query(None, max_length=_SEARCH_MAX_LENGTH),
    since: datetime | None = Query(None),
    until: datetime | None = Query(None),
    kinds: list[CCPairRunKind] | None = Query(None),
    cc_pair_ids: Annotated[
        list[int] | None, Query(max_length=CC_PAIR_RUN_BATCH_MAX)
    ] = None,
    status_groups: Annotated[list[CCPairRunStatusGroup] | None, Query()] = None,
    user: User = Depends(
        require_permission(Permission.MANAGE_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> CCPairRunsResolvableCountResponse:
    """How many runs ``POST /runs/resolve`` would mark for the same filter."""
    request = CCPairRunsResolveMatchingRequest(
        level=level,
        q=q,
        since=since,
        until=until,
        kinds=kinds,
        status_groups=status_groups,
        cc_pair_ids=cc_pair_ids,
    )
    scoped = _operated_open_levels(db_session, user, request)
    if scoped is None:
        return CCPairRunsResolvableCountResponse(count=0)
    kinds_wanted, run_filters = scoped
    return CCPairRunsResolvableCountResponse(
        count=count_matching_runs(db_session, kinds_wanted, run_filters)
    )


@router.post("/runs/resolve")
def resolve_indexing_runs(
    request: CCPairRunsResolveMatchingRequest,
    user: User = Depends(
        require_permission(Permission.MANAGE_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> CCPairRunsResolveMatchingResponse:
    """Marks every open run of the requested level, or of every level, that
    the fleet feed lists for the filter resolved, on the pairs the caller
    operates, and returns how many."""
    scoped = _operated_open_levels(db_session, user, request)
    if scoped is None:
        return CCPairRunsResolveMatchingResponse(resolved_count=0, cc_pair_ids=[])
    kinds, run_filters = scoped
    resolved = resolve_matching_runs__no_commit(db_session, kinds, run_filters, user.id)
    db_session.commit()
    for cc_pair_id, count in resolved.items():
        emit_audit_event(
            AuditAction.CC_PAIR_UPDATE,
            AuditOutcome.SUCCESS,
            actor=actor_from_user(user),
            resource_type="cc_pair",
            resource_id=cc_pair_id,
            extra={"resolved_matching_runs": count},
        )
    return CCPairRunsResolveMatchingResponse(
        resolved_count=sum(resolved.values()), cc_pair_ids=sorted(resolved)
    )


@router.get("/runs")
def get_indexing_runs(
    page_num: int = Query(0, ge=0),
    page_size: int = Query(10, ge=1, le=_RUNS_MAX_PAGE_SIZE),
    since: datetime | None = Query(None),
    until: datetime | None = Query(None),
    kinds: list[CCPairRunKind] | None = Query(None),
    status_groups: list[CCPairRunStatusGroup] | None = Query(None),
    q: str | None = Query(None, max_length=_SEARCH_MAX_LENGTH),
    errors: CCPairRunErrors | None = Query(None),
    superseded: bool | None = Query(None),
    resolved: bool | None = Query(None),
    cc_pair_ids: Annotated[
        list[int] | None, Query(max_length=CC_PAIR_RUN_BATCH_MAX)
    ] = None,
    user: User = Depends(
        require_permission(Permission.READ_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> IndexingRunsResponse:
    """The readable pairs' index attempts and permission syncs as one feed,
    newest first, filtered as a pair's own feed is. Each run names its pair."""
    pairs = _readable_cc_pairs(db_session, user, cc_pair_ids)
    wanted = [kind for kind in CCPairRunKind if kinds is None or kind in kinds]
    groups = None if status_groups is None else set(status_groups)
    # A source with one group sync for all its pairs logs it against whichever
    # pair ran it. A reader of any pair of that source sees it on their pair's
    # page, so the feed includes it too and names a pair they can read.
    readable_sources = {cc_pair.connector.source for cc_pair in pairs.values()}
    shared_sources = _shared_group_sync_sources() & readable_sources
    run_filter = CCPairRunFilter(
        cc_pair_ids=list(pairs),
        source=None,
        shared_sources=shared_sources,
        since=since,
        until=until,
        error_query=(q or "").strip() or None,
        status_groups=groups,
        errors=errors,
        superseded=superseded,
        resolved=resolved,
    )
    feed = fetch_run_feed(db_session, wanted, run_filter, page_num, page_size)
    page = feed.page
    is_connectors_admin = has_global_permission(user, Permission.MANAGE_CONNECTORS)
    # The targeted reindex route takes MANAGE_CONNECTORS, global or scoped, on top
    # of operating the pair, so a reader who merely created a pair cannot resolve.
    may_submit = (
        has_permission(user, Permission.MANAGE_CONNECTORS)
        is not PermissionAuthority.NONE
    )
    run_pairs = {
        (kind, run_id): _pair_of_run(db_session, page, pairs, kind, run_id)
        for kind, run_id in page.order
    }
    operate_ids = _managed_ids(
        db_session,
        user,
        {cc_pair.id for cc_pair in run_pairs.values()},
        CCPairAccessLevel.OPERATE,
        is_connectors_admin,
    )

    def ref(cc_pair: ConnectorCredentialPair) -> CCPairRef:
        return CCPairRef(
            id=cc_pair.id,
            name=cc_pair.name,
            source=cc_pair.connector.source,
            can_resolve=may_submit
            and cc_pair.id in operate_ids
            and connector_supports_targeted_reindex(
                cc_pair.connector.source, cc_pair.connector.input_type
            ),
            can_resolve_runs=may_submit and cc_pair.id in operate_ids,
        )

    return IndexingRunsResponse(
        items=[
            IndexingRun(cc_pair=ref(run_pairs[key]), run=item)
            for key, item in zip(page.order, feed.items, strict=True)
        ],
        total_items=feed.total_items,
        status_counts=feed.status_counts,
    )
