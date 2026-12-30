"""Queries behind a pair's run history. Each kind of run (index attempts,
document permission syncs, group syncs, prunes, connector checks) is windowed
and searched the same way, and one union pages every kind newest first, so no
page loads the runs before it."""

from collections import Counter
from collections.abc import Callable, Collection, Sequence
from datetime import datetime
from typing import Any, TypeVar
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    CompoundSelect,
    Select,
    Text,
    and_,
    any_,
    case,
    cast,
    exists,
    false,
    func,
    literal,
    or_,
    select,
    text,
    true,
    tuple_,
    union_all,
)
from sqlalchemy.orm import InstrumentedAttribute, Session, aliased

from onyx.configs.constants import DocumentSource
from onyx.db.cc_pair_run_resolution import (
    index_attempt_error_is_open,
    resolve_runs__no_commit,
    run_is_resolved,
    sync_attempt_error_is_open,
    sync_attempt_error_matches,
)
from onyx.db.cc_pair_runs_models import (
    CCPairRunFilter,
    CCPairRunPage,
    GroupSyncErrorCounts,
)
from onyx.db.enums import (
    CapabilityCheckRunStatus,
    CCPairRunErrors,
    CCPairRunKind,
    CCPairRunStatusGroup,
    IndexingStatus,
    IndexModelStatus,
    PermissionSyncStatus,
    SyncEntityKind,
    SyncStatus,
    SyncType,
)
from onyx.db.models import (
    CapabilityCheckRun,
    Connector,
    ConnectorCredentialPair,
    DocPermissionSyncAttempt,
    ExternalGroupPermissionSyncAttempt,
    IndexAttempt,
    IndexAttemptError,
    SearchSettings,
    SyncAttemptError,
    SyncRecord,
)
from onyx.db.permission_sync_attempt import (
    relevant_external_group_sync_attempts_filter,
    source_group_sync_is_cc_pair_agnostic,
)
from onyx.utils.batching import batch_generator

# Keyed by value, so a value two status enums share must group the same way.
# PermissionSyncStatus and SyncStatus values are all IndexingStatus values.
_STATUS_GROUPS: dict[str, CCPairRunStatusGroup] = {
    IndexingStatus.NOT_STARTED.value: CCPairRunStatusGroup.SCHEDULED,
    IndexingStatus.IN_PROGRESS.value: CCPairRunStatusGroup.RUNNING,
    IndexingStatus.SUCCESS.value: CCPairRunStatusGroup.SUCCEEDED,
    IndexingStatus.COMPLETED_WITH_ERRORS.value: CCPairRunStatusGroup.SUCCEEDED,
    IndexingStatus.FAILED.value: CCPairRunStatusGroup.FAILED,
    IndexingStatus.CANCELED.value: CCPairRunStatusGroup.CANCELED,
    IndexingStatus.INTERRUPTED.value: CCPairRunStatusGroup.CANCELED,
    CapabilityCheckRunStatus.RUNNING.value: CCPairRunStatusGroup.RUNNING,
    CapabilityCheckRunStatus.PASSED.value: CCPairRunStatusGroup.SUCCEEDED,
    CapabilityCheckRunStatus.FAILED_TO_RUN.value: CCPairRunStatusGroup.FAILED,
}

_StatusT = TypeVar(
    "_StatusT",
    IndexingStatus,
    PermissionSyncStatus,
    SyncStatus,
    CapabilityCheckRunStatus,
)
_RunT = TypeVar(
    "_RunT",
    IndexAttempt,
    DocPermissionSyncAttempt,
    ExternalGroupPermissionSyncAttempt,
    SyncRecord,
    CapabilityCheckRun,
)


# A queued or running run has not finished, so it stays in every window and
# has nothing to resolve or supersede yet.
_ACTIVE_GROUPS = frozenset(
    {CCPairRunStatusGroup.RUNNING, CCPairRunStatusGroup.SCHEDULED}
)
_SETTLED_GROUPS = frozenset(
    group for group in CCPairRunStatusGroup if group not in _ACTIVE_GROUPS
)


def _resolvable_groups(kind: CCPairRunKind) -> frozenset[CCPairRunStatusGroup]:
    """A running index run resolves, since resolving closes its errors so far
    and a later error or failure reopens it. Other kinds count failures without
    a time, so a running one has nothing to resolve yet."""
    if kind is CCPairRunKind.INDEXING:
        return _SETTLED_GROUPS | {CCPairRunStatusGroup.RUNNING}
    return _SETTLED_GROUPS


# Bounds each resolve statement on a fleet-wide resolve-matching.
_RESOLVE_BATCH_SIZE = 1000

# A run supersedes the runs before it once it succeeded or failed. A
# canceled or interrupted run, like one still going, leaves them open.
_SUPERSEDING_GROUPS = frozenset(
    {CCPairRunStatusGroup.SUCCEEDED, CCPairRunStatusGroup.FAILED}
)


def _statuses_in(
    statuses: type[_StatusT], groups: Collection[CCPairRunStatusGroup]
) -> list[_StatusT]:
    return [s for s in statuses if _STATUS_GROUPS[s.value] in groups]


def _runs_with_no_newer_success_or_failure(
    run_id: InstrumentedAttribute[int],
    time_created: InstrumentedAttribute[datetime],
    status: InstrumentedAttribute[_StatusT],
    statuses: type[_StatusT],
    history: Sequence[InstrumentedAttribute[Any]],
    *scope: ColumnElement[bool],
    superseders: ColumnElement[bool] | None = None,
) -> Select:
    """The runs within ``scope`` that no newer succeeded or failed run matching
    ``superseders`` follows on the same ``history``. It reads the whole history,
    so it is for the kinds that keep few runs."""
    superseding: ColumnElement[bool] = status.in_(
        _statuses_in(statuses, _SUPERSEDING_GROUPS)
    )
    if superseders is not None:
        superseding = and_(superseding, superseders)
    newer_successes_or_failures = (
        func.count()
        .filter(superseding)
        .over(
            partition_by=history,
            order_by=(time_created.desc(), run_id.desc()),
            # Every run newer than this one, so the newest has none.
            rows=(None, -1),
        )
    )
    runs = (
        select(run_id.label("id"), newer_successes_or_failures.label("newer"))
        .where(*scope)
        .subquery()
    )
    # An equality keeps Postgres's row estimate low enough to hash the NOT IN.
    return select(runs.c.id).where(runs.c.newer == 0)


def _open_permission_syncs(
    sync: type[DocPermissionSyncAttempt] | type[ExternalGroupPermissionSyncAttempt],
    cc_pair_ids: list[int],
    shared_sources: Collection[DocumentSource] = (),
) -> CompoundSelect:
    """The syncs of ``cc_pair_ids`` and of every pair of ``shared_sources`` that
    no newer succeeded or failed sync superseded on the same history: the
    pair's, or the source's for a shared source. These are the queued and
    running syncs, the newest succeeded or failed sync of each history, and the
    canceled syncs after it. A pair keeps every sync, so each part goes through
    an index and none reads the whole history."""
    superseding = _statuses_in(PermissionSyncStatus, _SUPERSEDING_GROUPS)
    # Own aliases: the feed already joins the pair and connector tables, and an
    # unaliased reference would correlate this set to the outer row's pair.
    pair = aliased(ConnectorCredentialPair)
    connector = aliased(Connector)
    settled = aliased(sync)
    newest_of_pair = (
        select(settled.id, settled.time_created)
        .where(
            settled.connector_credential_pair_id == pair.id,
            settled.status.in_(superseding),
        )
        .order_by(settled.time_created.desc(), settled.id.desc())
        .limit(1)
        .lateral("newest_of_pair")
    )
    is_shared = connector.source.in_(shared_sources)
    history: dict[str, Any] = {
        "partition_by": [
            case((is_shared, connector.source)),
            case((~is_shared, pair.id)),
        ],
        "order_by": [
            newest_of_pair.c.time_created.desc().nulls_last(),
            newest_of_pair.c.id.desc().nulls_last(),
        ],
    }
    newest = (
        select(
            pair.id.label("cc_pair_id"),
            func.first_value(newest_of_pair.c.id).over(**history).label("id"),
            func.first_value(newest_of_pair.c.time_created)
            .over(**history)
            .label("time_created"),
        )
        .select_from(pair)
        .join(connector, connector.id == pair.connector_id)
        .outerjoin(newest_of_pair, true())
        .where(or_(pair.id.in_(cc_pair_ids), is_shared))
        .cte()
    )
    active = aliased(sync)
    canceled = aliased(sync)
    return union_all(
        select(newest.c.id).where(newest.c.id.is_not(None)),
        select(active.id)
        .join(newest, newest.c.cc_pair_id == active.connector_credential_pair_id)
        .where(active.status.in_(_statuses_in(PermissionSyncStatus, _ACTIVE_GROUPS))),
        select(canceled.id)
        .join(newest, newest.c.cc_pair_id == canceled.connector_credential_pair_id)
        .where(
            canceled.status.in_(
                _statuses_in(PermissionSyncStatus, {CCPairRunStatusGroup.CANCELED})
            ),
            # One comparison, without an OR for a history that has no newest sync,
            # so the index on the history can start at that time.
            tuple_(canceled.time_created, canceled.id)
            > tuple_(
                func.coalesce(newest.c.time_created, text("'-infinity'::timestamptz")),
                func.coalesce(newest.c.id, 0),
            ),
        ),
    )


def _id_is_one_of(
    run_id: InstrumentedAttribute[int], ids: CompoundSelect
) -> ColumnElement[bool]:
    """``run_id IN ids`` that always reads by primary key. Postgres expects far too
    many open runs, and for a plain IN it can then choose to scan the history."""
    return run_id == any_(func.array(ids.scalar_subquery()))


def _lists_only_open_runs(
    run_filter: CCPairRunFilter, with_status_filter: bool
) -> bool:
    """Whether every run the filter keeps failed or holds open errors, and no
    newer run superseded it. A kind can then read only its open runs."""
    if run_filter.superseded is not False:
        return False
    if with_status_filter and run_filter.status_groups == {CCPairRunStatusGroup.FAILED}:
        return True
    # ``resolved`` True adds runs without errors to the ones ``errors`` keeps.
    return (
        run_filter.errors is CCPairRunErrors.UNRESOLVED
        and run_filter.resolved is not True
    )


def _no_item_errors(run_filter: CCPairRunFilter) -> ColumnElement[bool] | None:
    """The ``errors`` filter for a kind that records no per-item errors."""
    if run_filter.errors in (None, CCPairRunErrors.NONE):
        return None
    return false()


def _narrowed(
    stmt: Select,
    run_filter: CCPairRunFilter,
    time_created: InstrumentedAttribute[datetime],
    matches_error: Callable[[str], ColumnElement[bool]],
    status: InstrumentedAttribute[_StatusT],
    statuses: type[_StatusT],
    with_status_filter: bool,
    matches_errors: ColumnElement[bool] | None,
    has_newer_run: ColumnElement[bool],
    item_errors: ColumnElement[bool] | None,
    is_resolved: ColumnElement[bool],
) -> Select:
    """Applies the filter's shared axes. ``matches_errors`` is the kind's
    ``errors`` filter and ``is_resolved`` says an admin resolved the run."""
    # True when a newer succeeded or failed run of the kind follows the run on its
    # history, and the run failed or ended with item_errors. Index attempts pass none,
    # so their document errors stay open until they index or an admin resolves the run.
    # Postgres checks in this order, so most runs stop at the status.
    superseded = and_(
        or_(
            status.in_(_statuses_in(statuses, {CCPairRunStatusGroup.FAILED})),
            and_(
                status.in_(_statuses_in(statuses, _SETTLED_GROUPS)),
                false() if item_errors is None else item_errors,
            ),
        ),
        has_newer_run,
    )
    # A True closed-item axis widens what ``errors`` keeps, a False one narrows it.
    widened = [] if matches_errors is None else [matches_errors]
    narrowed: list[ColumnElement[bool]] = []
    for wanted, clause in (
        (run_filter.superseded, superseded),
        (run_filter.resolved, is_resolved),
    ):
        if wanted is True:
            widened.append(clause)
        elif wanted is False:
            narrowed.append(~clause)
    if widened:
        stmt = stmt.where(or_(*widened))
    if narrowed:
        stmt = stmt.where(*narrowed)
    active = status.in_(_statuses_in(statuses, _ACTIVE_GROUPS))
    if run_filter.since is not None:
        stmt = stmt.where(or_(time_created >= run_filter.since, active))
    if run_filter.until is not None:
        stmt = stmt.where(or_(time_created < run_filter.until, active))
    if run_filter.error_query:
        stmt = stmt.where(matches_error(run_filter.error_query))
    groups = run_filter.status_groups
    if with_status_filter and groups is not None:
        stmt = stmt.where(status.in_(_statuses_in(statuses, groups)))
    return stmt


def _index_runs(
    cc_pair_ids: list[int],
    settings_statuses: tuple[IndexModelStatus, ...] = (IndexModelStatus.PRESENT,),
    with_retries: bool = False,
) -> Select:
    """The pairs' index runs under the given search settings. A retry refetches
    chosen documents, so it is a run only ``with_retries``, and then only under
    the current model, since a job makes one attempt per model."""
    runs: ColumnElement[bool] = IndexAttempt.targeted_reindex_job_id.is_(None)
    if with_retries:
        runs = or_(runs, SearchSettings.status == IndexModelStatus.PRESENT)
    return (
        select(IndexAttempt)
        .join(SearchSettings)
        .where(
            IndexAttempt.connector_credential_pair_id.in_(cc_pair_ids),
            SearchSettings.status.in_(settings_statuses),
            runs,
        )
    )


def _group_sync_scope(run_filter: CCPairRunFilter) -> ColumnElement[bool]:
    """A single pair with a source reads the history its source shares. Any
    other scope reads rows by pair id, plus every row of its shared sources."""
    ids = run_filter.cc_pair_ids
    if len(ids) == 1 and run_filter.source is not None:
        return relevant_external_group_sync_attempts_filter(ids[0], run_filter.source)
    own = ExternalGroupPermissionSyncAttempt.connector_credential_pair_id.in_(ids)
    if not run_filter.shared_sources:
        return own
    return or_(
        own,
        ExternalGroupPermissionSyncAttempt.connector_credential_pair_id.in_(
            _pairs_of_sources(run_filter.shared_sources)
        ),
    )


def _pairs_of_sources(sources: set[DocumentSource]) -> Select:
    return (
        select(ConnectorCredentialPair.id)
        .join(ConnectorCredentialPair.connector)
        .where(Connector.source.in_(sources))
    )


def _open_group_syncs(run_filter: CCPairRunFilter) -> CompoundSelect:
    """The group syncs within ``_group_sync_scope`` that no newer sync
    superseded on the pair's history, or on the source's when the source logs
    one sync for all its pairs."""
    ids = run_filter.cc_pair_ids
    if len(ids) == 1 and run_filter.source is not None:
        shared = (
            {run_filter.source}
            if source_group_sync_is_cc_pair_agnostic(run_filter.source)
            else set()
        )
    else:
        shared = run_filter.shared_sources
    return _open_permission_syncs(ExternalGroupPermissionSyncAttempt, ids, shared)


def _index_attempt_runs(
    run_filter: CCPairRunFilter, with_status_filter: bool
) -> Select:
    # The feed also lists a model switch's runs, so their document errors
    # are visible before the swap.
    stmt = _index_runs(
        run_filter.cc_pair_ids,
        (IndexModelStatus.PRESENT, IndexModelStatus.FUTURE),
        with_retries=True,
    )
    own_errors = exists().where(IndexAttemptError.index_attempt_id == IndexAttempt.id)
    unresolved = own_errors.where(index_attempt_error_is_open())
    matches_errors: ColumnElement[bool] | None
    match run_filter.errors:
        case CCPairRunErrors.UNRESOLVED:
            matches_errors = unresolved
        case CCPairRunErrors.RESOLVED:
            matches_errors = and_(own_errors, ~unresolved)
        case CCPairRunErrors.NONE:
            matches_errors = ~own_errors
        case None:
            matches_errors = None
    # A run under another model or a targeted reindex leaves this model's
    # failure open. A full run supersedes a retry before it.
    newest = aliased(IndexAttempt)
    has_newer_run = ~IndexAttempt.id.in_(
        _runs_with_no_newer_success_or_failure(
            newest.id,
            newest.time_created,
            newest.status,
            IndexingStatus,
            [newest.connector_credential_pair_id, newest.search_settings_id],
            newest.connector_credential_pair_id.in_(run_filter.cc_pair_ids),
            superseders=newest.targeted_reindex_job_id.is_(None),
        )
    )

    # A search also reads the attempt's document errors, which carry the
    # message when the attempt itself finished without one.
    def matches_error(query: str) -> ColumnElement[bool]:
        return or_(
            IndexAttempt.error_msg.icontains(query, autoescape=True),
            own_errors.where(
                IndexAttemptError.failure_message.icontains(query, autoescape=True)
            ),
        )

    return _narrowed(
        stmt,
        run_filter,
        IndexAttempt.time_created,
        matches_error,
        IndexAttempt.status,
        IndexingStatus,
        with_status_filter,
        matches_errors,
        has_newer_run,
        None,
        run_is_resolved(CCPairRunKind.INDEXING, IndexAttempt.id),
    )


def _doc_permission_sync_runs(
    run_filter: CCPairRunFilter, with_status_filter: bool
) -> Select:
    stmt = select(DocPermissionSyncAttempt).where(
        DocPermissionSyncAttempt.connector_credential_pair_id.in_(
            run_filter.cc_pair_ids
        )
    )
    # A sync counts the documents it could not read. Only a resolution or a
    # newer sync closes them.
    unreadable = func.coalesce(DocPermissionSyncAttempt.docs_with_permission_errors, 0)
    matches_errors: ColumnElement[bool] | None
    match run_filter.errors:
        case CCPairRunErrors.UNRESOLVED:
            matches_errors = unreadable > 0
        case CCPairRunErrors.RESOLVED:
            matches_errors = false()
        case CCPairRunErrors.NONE:
            matches_errors = unreadable == 0
        case None:
            matches_errors = None
    open_syncs = _open_permission_syncs(
        DocPermissionSyncAttempt, run_filter.cc_pair_ids
    )
    if _lists_only_open_runs(run_filter, with_status_filter):
        stmt = stmt.where(_id_is_one_of(DocPermissionSyncAttempt.id, open_syncs))
    return _narrowed(
        stmt,
        run_filter,
        DocPermissionSyncAttempt.time_created,
        lambda query: DocPermissionSyncAttempt.error_message.icontains(
            query, autoescape=True
        ),
        DocPermissionSyncAttempt.status,
        PermissionSyncStatus,
        with_status_filter,
        matches_errors,
        DocPermissionSyncAttempt.id.not_in(open_syncs),
        unreadable > 0,
        run_is_resolved(CCPairRunKind.DOC_PERMISSION_SYNC, DocPermissionSyncAttempt.id),
    )


def _prune_errors(run_filter: CCPairRunFilter) -> ColumnElement[bool] | None:
    """The ``errors`` filter for a prune, which counts the documents it could not
    remove. Only a resolution or a newer prune closes them."""
    failed = SyncRecord.num_docs_failed
    match run_filter.errors:
        case CCPairRunErrors.UNRESOLVED:
            return failed > 0
        case CCPairRunErrors.RESOLVED:
            return false()
        case CCPairRunErrors.NONE:
            return failed == 0
        case None:
            return None


def _group_sync_runs(run_filter: CCPairRunFilter, with_status_filter: bool) -> Select:
    stmt = select(ExternalGroupPermissionSyncAttempt).where(
        _group_sync_scope(run_filter)
    )
    # The users and groups the sync could not read. They stay open until an
    # admin resolves them, so a newer sync does not supersede a run that has
    # them, failed or not, and the Errors level agrees with the row list and
    # the open count.
    own_errors = exists().where(
        SyncAttemptError.external_group_sync_attempt_id
        == ExternalGroupPermissionSyncAttempt.id
    )
    unresolved = own_errors.where(sync_attempt_error_is_open())
    matches_errors: ColumnElement[bool] | None
    match run_filter.errors:
        case CCPairRunErrors.UNRESOLVED:
            matches_errors = unresolved
        case CCPairRunErrors.RESOLVED:
            matches_errors = and_(own_errors, ~unresolved)
        case CCPairRunErrors.NONE:
            matches_errors = ~own_errors
        case None:
            matches_errors = None

    def matches_error(query: str) -> ColumnElement[bool]:
        return or_(
            ExternalGroupPermissionSyncAttempt.error_message.icontains(
                query, autoescape=True
            ),
            own_errors.where(sync_attempt_error_matches(query)),
        )

    open_syncs = _open_group_syncs(run_filter)
    if _lists_only_open_runs(run_filter, with_status_filter):
        stmt = stmt.where(
            _id_is_one_of(
                ExternalGroupPermissionSyncAttempt.id,
                union_all(
                    open_syncs,
                    select(SyncAttemptError.external_group_sync_attempt_id).where(
                        sync_attempt_error_is_open()
                    ),
                ),
            )
        )
    return _narrowed(
        stmt,
        run_filter,
        ExternalGroupPermissionSyncAttempt.time_created,
        matches_error,
        ExternalGroupPermissionSyncAttempt.status,
        PermissionSyncStatus,
        with_status_filter,
        matches_errors,
        and_(ExternalGroupPermissionSyncAttempt.id.not_in(open_syncs), ~unresolved),
        None,
        run_is_resolved(
            CCPairRunKind.GROUP_SYNC, ExternalGroupPermissionSyncAttempt.id
        ),
    )


def _prune_runs(run_filter: CCPairRunFilter, with_status_filter: bool) -> Select:
    stmt = select(SyncRecord).where(
        SyncRecord.entity_id.in_(run_filter.cc_pair_ids),
        SyncRecord.sync_type == SyncType.PRUNING,
    )
    newest = aliased(SyncRecord)
    has_newer_run = ~SyncRecord.id.in_(
        _runs_with_no_newer_success_or_failure(
            newest.id,
            newest.sync_start_time,
            newest.sync_status,
            SyncStatus,
            [newest.entity_id],
            newest.entity_id.in_(run_filter.cc_pair_ids),
            newest.sync_type == SyncType.PRUNING,
        )
    )
    return _narrowed(
        stmt,
        run_filter,
        SyncRecord.sync_start_time,
        lambda query: SyncRecord.error_message.icontains(query, autoescape=True),
        SyncRecord.sync_status,
        SyncStatus,
        with_status_filter,
        _prune_errors(run_filter),
        has_newer_run,
        SyncRecord.num_docs_failed > 0,
        run_is_resolved(CCPairRunKind.PRUNING, SyncRecord.id),
    )


def _report_text(path: str) -> ColumnElement[str]:
    """The values at a JSON path of a run's report, as one text to search."""
    return cast(func.jsonb_path_query_array(CapabilityCheckRun.report, path), Text)


def _check_runs(run_filter: CCPairRunFilter, with_status_filter: bool) -> Select:
    """The pairs' connector-scoped check runs, keyed by each pair's credential
    and connector. A check that fails is not a document error, so only the
    open and resolved error filters leave the kind out."""
    stmt = (
        select(CapabilityCheckRun)
        .join(
            ConnectorCredentialPair,
            and_(
                ConnectorCredentialPair.credential_id
                == CapabilityCheckRun.credential_id,
                ConnectorCredentialPair.connector_id == CapabilityCheckRun.connector_id,
            ),
        )
        .where(ConnectorCredentialPair.id.in_(run_filter.cc_pair_ids))
    )
    newest = aliased(CapabilityCheckRun)
    pair = aliased(ConnectorCredentialPair)
    pair_keys = select(pair.credential_id, pair.connector_id).where(
        pair.id.in_(run_filter.cc_pair_ids)
    )
    has_newer_run = ~CapabilityCheckRun.id.in_(
        _runs_with_no_newer_success_or_failure(
            newest.id,
            newest.time_created,
            newest.status,
            CapabilityCheckRunStatus,
            [newest.credential_id, newest.connector_id],
            tuple_(newest.credential_id, newest.connector_id).in_(pair_keys),
        )
    )
    return _narrowed(
        stmt,
        run_filter,
        CapabilityCheckRun.time_created,
        # A completed run keeps its check messages in the report, not in
        # error_message. Only the names and messages of the checks that apply
        # are searched: the response leaves out the rest and may hide findings.
        lambda query: or_(
            CapabilityCheckRun.error_message.icontains(query, autoescape=True),
            _report_text(
                "$.check_results[*] ? (@.applicable != false).display_name"
            ).icontains(query, autoescape=True),
            _report_text(
                "$.check_results[*] ? (@.applicable != false).message"
            ).icontains(query, autoescape=True),
        ),
        CapabilityCheckRun.status,
        CapabilityCheckRunStatus,
        with_status_filter,
        _no_item_errors(run_filter),
        has_newer_run,
        None,
        run_is_resolved(CCPairRunKind.CHECKS, CapabilityCheckRun.id),
    )


def _keyed(stmt: Select, kind: CCPairRunKind) -> Select:
    match kind:
        case CCPairRunKind.INDEXING:
            run_id, time_created = IndexAttempt.id, IndexAttempt.time_created
        case CCPairRunKind.DOC_PERMISSION_SYNC:
            run_id = DocPermissionSyncAttempt.id
            time_created = DocPermissionSyncAttempt.time_created
        case CCPairRunKind.GROUP_SYNC:
            run_id = ExternalGroupPermissionSyncAttempt.id
            time_created = ExternalGroupPermissionSyncAttempt.time_created
        case CCPairRunKind.PRUNING:
            run_id, time_created = SyncRecord.id, SyncRecord.sync_start_time
        case CCPairRunKind.CHECKS:
            run_id = CapabilityCheckRun.id
            time_created = CapabilityCheckRun.time_created
    return stmt.with_only_columns(
        literal(kind.value).label("kind"),
        run_id.label("id"),
        time_created.label("time_created"),
    )


def _runs_of_kind(
    kind: CCPairRunKind, run_filter: CCPairRunFilter, with_status_filter: bool
) -> Select:
    match kind:
        case CCPairRunKind.INDEXING:
            return _index_attempt_runs(run_filter, with_status_filter)
        case CCPairRunKind.DOC_PERMISSION_SYNC:
            return _doc_permission_sync_runs(run_filter, with_status_filter)
        case CCPairRunKind.GROUP_SYNC:
            return _group_sync_runs(run_filter, with_status_filter)
        case CCPairRunKind.PRUNING:
            return _prune_runs(run_filter, with_status_filter)
        case CCPairRunKind.CHECKS:
            return _check_runs(run_filter, with_status_filter)


def _rows_by_id(
    db_session: Session, model: type[_RunT], ids: list[int]
) -> dict[int, _RunT]:
    if not ids:
        return {}
    rows = db_session.scalars(select(model).where(model.id.in_(ids))).all()
    return {row.id: row for row in rows}


def get_cc_pair_run_page(
    db_session: Session,
    kinds: list[CCPairRunKind],
    run_filter: CCPairRunFilter,
    offset: int,
    limit: int,
) -> CCPairRunPage:
    """The page of the pair's runs of ``kinds``, newest first. Ties break on kind
    and id, so rows never swap between pages."""
    order: list[tuple[CCPairRunKind, int]] = []
    if kinds:
        feed = union_all(
            *(_keyed(_runs_of_kind(kind, run_filter, True), kind) for kind in kinds)
        ).subquery()
        rows = db_session.execute(
            select(feed.c.kind, feed.c.id)
            .order_by(feed.c.time_created.desc(), feed.c.kind, feed.c.id.desc())
            .offset(offset)
            .limit(limit)
        ).all()
        order = [(CCPairRunKind(kind), run_id) for kind, run_id in rows]

    def ids_of(kind: CCPairRunKind) -> list[int]:
        return [run_id for run_kind, run_id in order if run_kind == kind]

    index_attempts = _rows_by_id(
        db_session, IndexAttempt, ids_of(CCPairRunKind.INDEXING)
    )
    doc_permission_syncs = _rows_by_id(
        db_session, DocPermissionSyncAttempt, ids_of(CCPairRunKind.DOC_PERMISSION_SYNC)
    )
    group_syncs = _rows_by_id(
        db_session, ExternalGroupPermissionSyncAttempt, ids_of(CCPairRunKind.GROUP_SYNC)
    )
    prune_runs = _rows_by_id(db_session, SyncRecord, ids_of(CCPairRunKind.PRUNING))
    check_runs = _rows_by_id(
        db_session, CapabilityCheckRun, ids_of(CCPairRunKind.CHECKS)
    )
    loaded = {
        CCPairRunKind.INDEXING: index_attempts.keys(),
        CCPairRunKind.DOC_PERMISSION_SYNC: doc_permission_syncs.keys(),
        CCPairRunKind.GROUP_SYNC: group_syncs.keys(),
        CCPairRunKind.PRUNING: prune_runs.keys(),
        CCPairRunKind.CHECKS: check_runs.keys(),
    }
    return CCPairRunPage(
        order=[(kind, run_id) for kind, run_id in order if run_id in loaded[kind]],
        index_attempts=index_attempts,
        doc_permission_syncs=doc_permission_syncs,
        group_syncs=group_syncs,
        prune_runs=prune_runs,
        check_runs=check_runs,
    )


def _id_and_pair_columns(
    kind: CCPairRunKind,
) -> tuple[
    InstrumentedAttribute[int],
    InstrumentedAttribute[int] | InstrumentedAttribute[int | None],
]:
    match kind:
        case CCPairRunKind.INDEXING:
            return IndexAttempt.id, IndexAttempt.connector_credential_pair_id
        case CCPairRunKind.DOC_PERMISSION_SYNC:
            return (
                DocPermissionSyncAttempt.id,
                DocPermissionSyncAttempt.connector_credential_pair_id,
            )
        case CCPairRunKind.GROUP_SYNC:
            return (
                ExternalGroupPermissionSyncAttempt.id,
                ExternalGroupPermissionSyncAttempt.connector_credential_pair_id,
            )
        case CCPairRunKind.PRUNING:
            return SyncRecord.id, SyncRecord.entity_id
        case CCPairRunKind.CHECKS:
            return CapabilityCheckRun.id, ConnectorCredentialPair.id


def _resolvable(
    run_filter: CCPairRunFilter, kind: CCPairRunKind, **update: object
) -> CCPairRunFilter:
    """The filter narrowed to the kind's runs that can be resolved."""
    groups = run_filter.status_groups
    resolvable: set[CCPairRunStatusGroup] = set(_resolvable_groups(kind))
    if groups is not None:
        resolvable &= set(groups)
    return run_filter.model_copy(update={**update, "status_groups": resolvable})


def _run_pairs(kind: CCPairRunKind, run_filter: CCPairRunFilter) -> Select:
    """(run id, pair id) of the kind's runs the filter keeps. A run with no
    pair has none to resolve against, so it is left out."""
    run_id, pair_id = _id_and_pair_columns(kind)
    return (
        _runs_of_kind(kind, run_filter, True)
        .with_only_columns(run_id, pair_id)
        .where(pair_id.is_not(None))
    )


def get_group_sync_error_counts(
    db_session: Session, attempt_ids: list[int]
) -> dict[int, GroupSyncErrorCounts]:
    """Per group sync, its failed users and groups. Syncs with none are absent."""
    if not attempt_ids:
        return {}
    stmt = (
        select(
            SyncAttemptError.external_group_sync_attempt_id,
            func.count().filter(SyncAttemptError.entity_kind == SyncEntityKind.USER),
            func.count().filter(SyncAttemptError.entity_kind == SyncEntityKind.GROUP),
            func.count().filter(sync_attempt_error_is_open()),
        )
        .where(SyncAttemptError.external_group_sync_attempt_id.in_(attempt_ids))
        .group_by(SyncAttemptError.external_group_sync_attempt_id)
    )
    return {
        attempt_id: GroupSyncErrorCounts(
            users=users, groups=groups, open_count=open_count
        )
        for attempt_id, users, groups, open_count in db_session.execute(stmt).all()
    }


def get_resolvable_runs(
    db_session: Session,
    kinds: list[CCPairRunKind],
    run_filter: CCPairRunFilter,
    runs: list[tuple[CCPairRunKind, int]],
) -> dict[tuple[CCPairRunKind, int], int]:
    """The runs among ``runs`` in the feed of ``kinds`` that failed or hold open
    errors, each with the pair it ran on. Only those have something to
    resolve."""
    found: dict[tuple[CCPairRunKind, int], int] = {}
    failed = run_filter.model_copy(
        update={"status_groups": {CCPairRunStatusGroup.FAILED}}
    )
    for kind in kinds:
        ids = [run_id for run_kind, run_id in runs if run_kind == kind]
        if not ids:
            continue
        run_id, _ = _id_and_pair_columns(kind)
        for narrowed in (
            failed,
            _resolvable(run_filter, kind, errors=CCPairRunErrors.UNRESOLVED),
        ):
            stmt = _run_pairs(kind, narrowed).where(run_id.in_(ids))
            for found_id, found_pair in db_session.execute(stmt).all():
                found[(kind, found_id)] = found_pair
    return found


def count_runs_by_pair(
    db_session: Session,
    kinds: list[CCPairRunKind],
    run_filters: list[CCPairRunFilter],
) -> Counter[int]:
    """Per pair, how many runs of ``kinds`` the filters keep. The filters are
    one per level, so no run counts twice."""
    counts: Counter[int] = Counter()
    for run_filter in run_filters:
        if not run_filter.cc_pair_ids:
            continue
        for kind in kinds:
            _, pair_id = _id_and_pair_columns(kind)
            stmt = (
                _runs_of_kind(kind, run_filter, True)
                .with_only_columns(pair_id, func.count())
                .group_by(pair_id)
            )
            for cc_pair_id, count in db_session.execute(stmt).all():
                if cc_pair_id is not None:
                    counts[cc_pair_id] += count
    return counts


def count_open_runs_by_pair(
    db_session: Session,
    kinds: list[CCPairRunKind],
    run_filters: list[CCPairRunFilter],
    cc_pairs: list[ConnectorCredentialPair],
    shared_group_sync_sources: set[DocumentSource],
) -> Counter[int]:
    """Like ``count_runs_by_pair``, also crediting open shared-source
    ``GROUP_SYNC`` runs to every perm-synced sibling pair of that source."""
    counts = count_runs_by_pair(db_session, kinds, run_filters)
    if CCPairRunKind.GROUP_SYNC not in kinds or not shared_group_sync_sources:
        return counts

    perm_shared_pairs = [
        cc_pair
        for cc_pair in cc_pairs
        if cc_pair.access_type.is_perm_synced()
        and cc_pair.connector.source in shared_group_sync_sources
    ]
    if not perm_shared_pairs:
        return counts

    own_group_counts: Counter[int] = Counter()
    source_totals: Counter[DocumentSource] = Counter()
    for run_filter in run_filters:
        if not run_filter.cc_pair_ids:
            continue
        _, pair_id = _id_and_pair_columns(CCPairRunKind.GROUP_SYNC)
        stmt = (
            _runs_of_kind(CCPairRunKind.GROUP_SYNC, run_filter, True)
            .join(ConnectorCredentialPair, ConnectorCredentialPair.id == pair_id)
            .join(Connector, Connector.id == ConnectorCredentialPair.connector_id)
            .where(Connector.source.in_(shared_group_sync_sources))
            .with_only_columns(pair_id, Connector.source, func.count())
            .group_by(pair_id, Connector.source)
        )
        for recorder_pair_id, source, run_count in db_session.execute(stmt).all():
            if recorder_pair_id is not None:
                own_group_counts[recorder_pair_id] += run_count
                source_totals[source] += run_count

    for cc_pair in perm_shared_pairs:
        missing = source_totals[cc_pair.connector.source] - own_group_counts[cc_pair.id]
        if missing > 0:
            counts[cc_pair.id] += missing
    return counts


def get_superseded_runs(
    db_session: Session,
    run_filter: CCPairRunFilter,
    runs: list[tuple[CCPairRunKind, int]],
) -> set[tuple[CCPairRunKind, int]]:
    """The runs among ``runs`` that a newer run of their kind superseded on the
    histories ``run_filter`` scopes."""
    found: set[tuple[CCPairRunKind, int]] = set()
    unfiltered = run_filter.model_copy(
        update={
            "since": None,
            "until": None,
            "error_query": None,
            "errors": None,
            "superseded": None,
            "resolved": None,
        }
    )
    for kind in CCPairRunKind:
        ids = [run_id for run_kind, run_id in runs if run_kind == kind]
        if not ids:
            continue
        run_id, _ = _id_and_pair_columns(kind)
        superseded_only = unfiltered.model_copy(
            update={
                "superseded": True,
                "cc_pair_ids": _pairs_of_runs(db_session, kind, unfiltered, ids),
            }
        )
        stmt = (
            _runs_of_kind(kind, superseded_only, False)
            .with_only_columns(run_id)
            .where(run_id.in_(ids))
        )
        found.update((kind, found_id) for found_id in db_session.scalars(stmt).all())
    return found


def _pairs_of_runs(
    db_session: Session,
    kind: CCPairRunKind,
    run_filter: CCPairRunFilter,
    ids: list[int],
) -> list[int]:
    """The filter's pairs narrowed to those the runs ran on, so a fleet page
    reads only its own pairs' histories. A single pair keeps its source scope."""
    if len(run_filter.cc_pair_ids) == 1:
        return run_filter.cc_pair_ids
    run_id, pair_id = _id_and_pair_columns(kind)
    stmt = (
        _runs_of_kind(kind, run_filter, False)
        .with_only_columns(pair_id)
        .where(run_id.in_(ids))
        .distinct()
    )
    return [found for found in db_session.scalars(stmt).all() if found is not None]


def count_matching_runs(
    db_session: Session,
    kinds: list[CCPairRunKind],
    run_filters: list[CCPairRunFilter],
) -> int:
    """How many runs of ``kinds`` the filters keep, which is what
    ``resolve_matching_runs__no_commit`` marks for the same filters. The
    filters are one per level, so no run counts twice."""
    total = 0
    for run_filter in run_filters:
        for kind in kinds:
            matching = _run_pairs(kind, _resolvable(run_filter, kind)).subquery()
            total += db_session.scalar(select(func.count()).select_from(matching)) or 0
    return total


def resolve_matching_runs__no_commit(
    db_session: Session,
    kinds: list[CCPairRunKind],
    run_filters: list[CCPairRunFilter],
    user_id: UUID | None,
) -> dict[int, int]:
    """Resolves every run of ``kinds`` the filters keep and returns how many it
    changed per pair. The run ids are read first, bounded by the open runs of
    the operated pairs, since resolving needs them to close an index run's
    errors, including a run resolved before that gained new ones. They resolve
    in batches, so no statement grows with the matching history."""
    matching: dict[tuple[CCPairRunKind, int], int] = {}
    for run_filter in run_filters:
        for kind in kinds:
            stmt = _run_pairs(kind, _resolvable(run_filter, kind))
            for found_id, found_pair in db_session.execute(stmt).all():
                matching[(kind, found_id)] = found_pair
    resolved: Counter[int] = Counter()
    for batch in batch_generator(matching.items(), _RESOLVE_BATCH_SIZE):
        resolved.update(
            resolve_runs__no_commit(db_session, dict(batch), user_id).values()
        )
    return dict(resolved)


def _status_column(kind: CCPairRunKind) -> InstrumentedAttribute:
    match kind:
        case CCPairRunKind.INDEXING:
            return IndexAttempt.status
        case CCPairRunKind.DOC_PERMISSION_SYNC:
            return DocPermissionSyncAttempt.status
        case CCPairRunKind.GROUP_SYNC:
            return ExternalGroupPermissionSyncAttempt.status
        case CCPairRunKind.PRUNING:
            return SyncRecord.sync_status
        case CCPairRunKind.CHECKS:
            return CapabilityCheckRun.status


def count_cc_pair_runs_by_status_group(
    db_session: Session, kinds: list[CCPairRunKind], run_filter: CCPairRunFilter
) -> dict[CCPairRunStatusGroup, int]:
    """Runs of ``kinds`` per status group. The status filter is left out, so the
    counts hold still while one is applied."""
    counts = dict.fromkeys(CCPairRunStatusGroup, 0)
    for kind in kinds:
        runs = (
            _runs_of_kind(kind, run_filter, False)
            .with_only_columns(_status_column(kind).label("status"))
            .subquery()
        )
        for status, count in db_session.execute(
            select(runs.c.status, func.count()).group_by(runs.c.status)
        ).all():
            counts[_STATUS_GROUPS[status.value]] += count
    return counts


def count_pairs_indexing(db_session: Session, cc_pair_ids: list[int]) -> int:
    """How many of the pairs have a full index run in progress, backfills
    included. A retry refetches chosen documents, so it does not make a pair
    indexing."""
    running = (
        _index_runs(cc_pair_ids)
        .where(IndexAttempt.status == IndexingStatus.IN_PROGRESS)
        .subquery()
    )
    stmt = select(func.count(func.distinct(running.c.connector_credential_pair_id)))
    return db_session.scalar(stmt) or 0


def get_index_runs_since(
    db_session: Session, cc_pair_ids: list[int], since: datetime | None
) -> list[IndexAttempt]:
    """The pairs' index runs created or ended since ``since``, plus any still
    active, oldest first. A retry is a run here, so the chart shows its fetch.
    ``time_updated`` is left out because checkpoint cleanup touches old runs."""
    stmt = _index_runs(cc_pair_ids, with_retries=True)
    if since is not None:
        stmt = stmt.where(
            or_(
                IndexAttempt.time_created >= since,
                IndexAttempt.end_time >= since,
                IndexAttempt.status.in_(_statuses_in(IndexingStatus, _ACTIVE_GROUPS)),
            )
        )
    return list(db_session.scalars(stmt.order_by(IndexAttempt.time_created)).all())
