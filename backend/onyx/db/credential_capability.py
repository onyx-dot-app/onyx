"""DB accessors for the latest-only credential capability reports.

One row per (credential, connector-scope): ``connector_id`` NULL is the
config-less credential-time report, non-NULL is one per attached connector.
Writers upsert against the scope's partial unique index, so concurrent writers
resolve to one row instead of racing an insert.

Two writer classes share these rows, with fixed precedence: granular named-check
runs write through ``upsert_completed_capability_report`` and replace whatever
is stored (latest-only truth); the coarse blocking-validation recorder writes
through the ``unless_granular`` variant and never replaces a granular report or
disturbs a run in flight. ``mark_capability_report_running`` and
``mark_stale_capability_runs_failed`` belong to the check-runner lifecycle: the
mark claims the row for a fresh run attempt (``run_id``) with a deadline the
worker renews as checks finish, while the last completed report stays readable,
and the sweep retires marks past their deadline to FAILED_TO_RUN. The attempt's
terminal writes are fenced on ``run_id``, so a superseded attempt can never
mislabel its successor's row; the sweep preserves ``run_id`` when retiring, so
the same attempt's late completion still lands (the self-heal for a run that
was merely slow).
"""

from datetime import datetime, timedelta
from typing import Any, TypedDict
from uuid import UUID, uuid4

from sqlalchemy import (
    ColumnElement,
    and_,
    delete,
    func,
    literal_column,
    or_,
    select,
    text,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from onyx.configs.constants import DocumentSource
from onyx.connectors.capability_checks.models import CredentialCapabilityReport
from onyx.db.enums import (
    CapabilityCheckRunStatus,
    CapabilityCheckTrigger,
    CapabilityReportRunStatus,
)
from onyx.db.models import (
    CapabilityCheckRun,
    Connector,
    CredentialCapabilityReportRow,
)

STALE_RUN_ERROR = "The run did not finish before its time ran out."

# A stored report is granular when any check result came from a named check;
# report serialization always writes ``is_fallback`` explicitly.
_STORED_REPORT_IS_NOT_GRANULAR: ColumnElement[bool] = or_(
    CredentialCapabilityReportRow.report.is_(None),
    ~func.jsonb_path_exists(
        CredentialCapabilityReportRow.report,
        literal_column("'$.check_results[*] ? (@.is_fallback == false)'::jsonpath"),
    ),
)

_RUN_DEADLINE_PASSED: ColumnElement[bool] = or_(
    CredentialCapabilityReportRow.run_deadline_at.is_(None),
    CredentialCapabilityReportRow.run_deadline_at <= func.statement_timestamp(),
)


class _CapabilityReportValues(TypedDict, total=False):
    """Columns an upsert may write; each writer passes only what it changes."""

    source: DocumentSource
    trigger: CapabilityCheckTrigger
    report: dict[str, Any]
    connector_config_hash: str | None
    run_status: CapabilityReportRunStatus
    run_started_at: ColumnElement[datetime]
    run_deadline_at: ColumnElement[datetime]
    run_id: UUID | None
    time_updated: ColumnElement[datetime]


def _connector_scope_clause(connector_id: int | None) -> ColumnElement[bool]:
    """WHERE clause selecting the scope's row within one credential."""
    if connector_id is None:
        return CredentialCapabilityReportRow.connector_id.is_(None)
    return CredentialCapabilityReportRow.connector_id == connector_id


def _scope_conflict_kwargs(connector_id: int | None) -> dict[str, Any]:
    """ON CONFLICT inference for the row's scope-specific partial index."""
    index_elements = [CredentialCapabilityReportRow.credential_id]
    index_where = "connector_id IS NULL"
    if connector_id is not None:
        index_elements.append(CredentialCapabilityReportRow.connector_id)
        index_where = "connector_id IS NOT NULL"
    return {"index_elements": index_elements, "index_where": text(index_where)}


def _upsert_row(
    db_session: Session,
    *,
    credential_id: int,
    connector_id: int | None,
    values: _CapabilityReportValues,
    update_where: ColumnElement[bool] | None = None,
) -> CredentialCapabilityReportRow | None:
    """Inserts or updates the scope's single row with ``values``.

    Columns absent from ``values`` keep their stored value on the update path,
    which is how RUNNING marks preserve the previous report and completion
    writes preserve ``run_started_at``. The statement executes immediately, but
    the caller owns the transaction and must commit. ``update_where`` guards
    only the conflict-update path: when the stored row fails it, nothing is
    written and None is returned.
    """
    # Stamp both the insert and the conflict-update path explicitly: the model's
    # ``onupdate`` is not applied to ON CONFLICT SET clauses, and the ``now()``
    # defaults are transaction-start time, which would stamp every write of one
    # transaction identically.
    stamped: _CapabilityReportValues = {
        **values,
        "time_updated": func.statement_timestamp(),
    }
    stmt = (
        insert(CredentialCapabilityReportRow)
        .values(credential_id=credential_id, connector_id=connector_id, **stamped)
        .on_conflict_do_update(
            **_scope_conflict_kwargs(connector_id),
            set_=stamped,
            where=update_where,
        )
        .returning(CredentialCapabilityReportRow)
    )
    # ``populate_existing``: without it, RETURNING resolves to the stale
    # identity-map instance when the caller's session already holds this row.
    return db_session.scalars(
        stmt, execution_options={"populate_existing": True}
    ).one_or_none()


def _end_check_runs(
    db_session: Session,
    run_ids: list[UUID],
    *,
    status: CapabilityCheckRunStatus,
    report: CredentialCapabilityReport | None = None,
    error_message: str | None = None,
    open_only: bool = True,
) -> None:
    """Closes the history rows of ``run_ids``. A failure mark closes only open
    rows, so it never clobbers a completion; a completion that the report row
    accepted lands even on a row the sweep retired, as the report did."""
    if not run_ids:
        return
    where = [CapabilityCheckRun.run_id.in_(run_ids)]
    if open_only:
        where.append(CapabilityCheckRun.status == CapabilityCheckRunStatus.RUNNING)
    db_session.execute(
        update(CapabilityCheckRun)
        .where(*where)
        .values(
            status=status,
            report=report.model_dump(mode="json") if report is not None else None,
            error_message=error_message,
            time_finished=func.statement_timestamp(),
        )
    )


def _completed_values(
    connector_id: int | None,
    source: DocumentSource,
    trigger: CapabilityCheckTrigger,
    report: CredentialCapabilityReport,
    connector_config_hash: str | None,
) -> _CapabilityReportValues:
    # A connector-scoped report always ran against a config, a credential-time
    # one never did; enforcing the pairing keeps an omitted hash from silently
    # erasing the staleness signal. ``connector_id`` is taken only for this.
    if (connector_id is None) != (connector_config_hash is None):
        raise ValueError(
            "Connector-scoped reports must carry a config hash; credential-scoped "
            "reports must not."
        )
    return {
        "source": source,
        "trigger": trigger,
        "report": report.model_dump(mode="json"),
        "connector_config_hash": connector_config_hash,
        "run_status": CapabilityReportRunStatus.COMPLETED,
    }


def upsert_completed_capability_report(
    db_session: Session,
    *,
    credential_id: int,
    connector_id: int | None,
    source: DocumentSource,
    trigger: CapabilityCheckTrigger,
    report: CredentialCapabilityReport,
    connector_config_hash: str | None = None,
    run_id: UUID | None = None,
) -> CredentialCapabilityReportRow | None:
    """Writes a finished report onto the scope's row (latest-only replace).

    With ``run_id`` the write is fenced to the attempt that claimed the row: it
    compiles to a conditional UPDATE (never an insert) and lands only while the
    stored ``run_id`` still matches, so a superseded attempt's completion is
    discarded instead of mislabeling its successor's row. Retirement preserves
    ``run_id``, so the same attempt's late completion still lands (the self-heal
    for a run that was merely slow). Returns None when the fence discarded the
    write.

    Without ``run_id`` (tasks enqueued before the fence deployed) the write
    lands only on a row whose stored ``run_id`` is NULL: pre-migration marks are
    all NULL, so a legacy task still completes normally, but a row reclaimed by
    a post-deploy attempt is untouchable. The fence is therefore unconditional,
    with no transition-window exception.
    """
    values = _completed_values(
        connector_id, source, trigger, report, connector_config_hash
    )
    if run_id is None:
        return _upsert_row(
            db_session,
            credential_id=credential_id,
            connector_id=connector_id,
            values=values,
            update_where=CredentialCapabilityReportRow.run_id.is_(None),
        )
    stamped: _CapabilityReportValues = {
        **values,
        # Mirrors ``_upsert_row``: model ``onupdate`` does not apply here.
        "time_updated": func.statement_timestamp(),
    }
    stmt = (
        update(CredentialCapabilityReportRow)
        .where(
            CredentialCapabilityReportRow.credential_id == credential_id,
            _connector_scope_clause(connector_id),
            # The fence. A NULL stored ``run_id`` (recorder write, legacy row)
            # never matches: an attempt that lost the row cannot write back.
            CredentialCapabilityReportRow.run_id == run_id,
        )
        .values(**stamped)
        .returning(CredentialCapabilityReportRow)
    )
    row = db_session.scalars(
        stmt, execution_options={"populate_existing": True}
    ).one_or_none()
    if row is not None:
        _end_check_runs(
            db_session,
            [run_id],
            status=(
                CapabilityCheckRunStatus.FAILED
                if report.required_failures()
                else CapabilityCheckRunStatus.PASSED
            ),
            report=report,
            open_only=False,
        )
    return row


def upsert_completed_capability_report_unless_granular(
    db_session: Session,
    *,
    credential_id: int,
    connector_id: int | None,
    source: DocumentSource,
    trigger: CapabilityCheckTrigger,
    report: CredentialCapabilityReport,
    connector_config_hash: str | None = None,
) -> CredentialCapabilityReportRow | None:
    """Writes a finished report unless the stored one came from named checks.

    The "unless" is not Python logic: it compiles into the statement as ``ON
    CONFLICT DO UPDATE ... WHERE <stored report is not granular>``. A
    read-then-decide here would race a concurrent granular write; Postgres
    evaluates the guard against the stored row atomically, so a granular report
    can never be replaced by this coarse write (the no-clobber rule). A row
    marked RUNNING is likewise left alone: this coarse signal is a strict subset
    of the granular run in flight, and overwriting the mark would strand that
    attempt's fenced completion. Returns None when the stored row was preserved.
    """
    return _upsert_row(
        db_session,
        credential_id=credential_id,
        connector_id=connector_id,
        values={
            **_completed_values(
                connector_id, source, trigger, report, connector_config_hash
            ),
            "run_id": None,
        },
        # The "unless": evaluated by Postgres inside the upsert, not here.
        update_where=and_(
            _STORED_REPORT_IS_NOT_GRANULAR,
            CredentialCapabilityReportRow.run_status
            != CapabilityReportRunStatus.RUNNING,
        ),
    )


def mark_capability_report_running(
    db_session: Session,
    *,
    credential_id: int,
    connector_id: int | None,
    source: DocumentSource,
    trigger: CapabilityCheckTrigger,
    lease: timedelta,
    active_within: timedelta | None,
) -> CredentialCapabilityReportRow | None:
    """Flags the scope's row RUNNING unless a live run already is.

    The previous COMPLETED ``report`` stays readable while the run is in flight.
    The guard compiles into ``ON CONFLICT DO UPDATE ... WHERE``, evaluated
    atomically by Postgres so concurrent triggers cannot double-mark. A stored
    RUNNING mark blocks the new one while it is before its deadline and, when
    ``active_within`` is set, started less than ``active_within`` ago; any
    other mark is a dead or replaceable run and is replaced. The new mark's
    deadline is ``lease`` from now, and it stamps a fresh ``run_id`` claiming
    the row for this attempt; the attempt's terminal writes are fenced on it.
    Returns None when an active run blocked the mark. The mark also opens the
    run's history row.
    """
    replaceable = [
        CredentialCapabilityReportRow.run_status != CapabilityReportRunStatus.RUNNING,
        _RUN_DEADLINE_PASSED,
    ]
    if active_within is not None:
        replaceable.extend(
            [
                CredentialCapabilityReportRow.run_started_at.is_(None),
                CredentialCapabilityReportRow.run_started_at
                < func.statement_timestamp() - active_within,
            ]
        )
    row = _upsert_row(
        db_session,
        credential_id=credential_id,
        connector_id=connector_id,
        values={
            "source": source,
            "trigger": trigger,
            "run_status": CapabilityReportRunStatus.RUNNING,
            "run_started_at": func.statement_timestamp(),
            "run_deadline_at": func.statement_timestamp() + lease,
            "run_id": uuid4(),
        },
        update_where=or_(*replaceable),
    )
    if row is None:
        return None
    # A mark that replaced a stale RUNNING mark retires that run's history row,
    # which the sweep could no longer find once the report row carries a new run_id.
    db_session.execute(
        update(CapabilityCheckRun)
        .where(
            CapabilityCheckRun.credential_id == credential_id,
            (
                CapabilityCheckRun.connector_id.is_(None)
                if connector_id is None
                else CapabilityCheckRun.connector_id == connector_id
            ),
            CapabilityCheckRun.status == CapabilityCheckRunStatus.RUNNING,
            CapabilityCheckRun.run_id != row.run_id,
        )
        .values(
            status=CapabilityCheckRunStatus.FAILED_TO_RUN,
            error_message=STALE_RUN_ERROR,
            time_finished=func.statement_timestamp(),
        )
    )
    db_session.add(
        CapabilityCheckRun(
            credential_id=credential_id,
            connector_id=connector_id,
            run_id=row.run_id,
            trigger=trigger,
            status=CapabilityCheckRunStatus.RUNNING,
        )
    )
    db_session.flush()
    return row


def renew_capability_run_deadline(
    db_session: Session,
    *,
    credential_id: int,
    connector_id: int | None,
    run_id: UUID,
    lease: timedelta,
) -> bool:
    """Moves the run's deadline to ``lease`` from now. False when the row no
    longer belongs to ``run_id``: a newer run replaced it, or the scope was
    deleted. A row the sweep retired still belongs to the run, so its late
    completion can land."""
    renewed = db_session.scalar(
        update(CredentialCapabilityReportRow)
        .where(
            CredentialCapabilityReportRow.credential_id == credential_id,
            _connector_scope_clause(connector_id),
            CredentialCapabilityReportRow.run_id == run_id,
        )
        .values(run_deadline_at=func.statement_timestamp() + lease)
        .returning(CredentialCapabilityReportRow.id)
    )
    return renewed is not None


def effective_run_status(
    row: CredentialCapabilityReportRow, now: datetime
) -> CapabilityReportRunStatus:
    """The row's run status as readers see it: a RUNNING mark past its
    deadline is a dead run, FAILED_TO_RUN before the sweep retires it."""
    if row.run_status == CapabilityReportRunStatus.RUNNING and (
        row.run_deadline_at is None or row.run_deadline_at <= now
    ):
        return CapabilityReportRunStatus.FAILED_TO_RUN
    return row.run_status


def mark_capability_run_failed(
    db_session: Session,
    *,
    credential_id: int,
    connector_id: int | None,
    run_id: UUID | None = None,
    error_message: str | None = None,
) -> None:
    """Retires the scope's RUNNING mark to FAILED_TO_RUN; the report survives.

    For runs that verifiably will not happen (the trigger endpoint's failed
    enqueue) and for a failing task's own exit write: FAILED_TO_RUN is the truth
    pollers should read, and it does not block re-marking, so the scope stays
    immediately re-triggerable. Guarded on RUNNING so a completion that raced
    this write is never clobbered, and fenced to the caller's attempt so a
    superseded attempt cannot fail-mark its successor. ``run_id`` None is the
    legacy-task fence: it matches only a stored NULL (a pre-migration mark),
    mirroring the completion writer. ``error_message`` goes on the run's
    history row.
    """
    where = [
        CredentialCapabilityReportRow.credential_id == credential_id,
        _connector_scope_clause(connector_id),
        CredentialCapabilityReportRow.run_status == CapabilityReportRunStatus.RUNNING,
        (
            CredentialCapabilityReportRow.run_id.is_(None)
            if run_id is None
            else CredentialCapabilityReportRow.run_id == run_id
        ),
    ]
    stmt = (
        update(CredentialCapabilityReportRow)
        .where(*where)
        .values(
            run_status=CapabilityReportRunStatus.FAILED_TO_RUN,
            time_updated=func.statement_timestamp(),
        )
    )
    db_session.execute(stmt)
    if run_id is not None:
        _end_check_runs(
            db_session,
            [run_id],
            status=CapabilityCheckRunStatus.FAILED_TO_RUN,
            error_message=error_message,
        )


def get_sources_with_running_capability_runs(
    db_session: Session,
) -> list[DocumentSource]:
    """Returns the distinct sources holding a row currently marked RUNNING."""
    stmt = (
        select(CredentialCapabilityReportRow.source)
        .where(
            CredentialCapabilityReportRow.run_status
            == CapabilityReportRunStatus.RUNNING
        )
        .distinct()
    )
    return list(db_session.scalars(stmt).all())


def mark_stale_capability_runs_failed(
    db_session: Session, *, source: DocumentSource
) -> int:
    """Retires the source's dead runs: RUNNING rows past their deadline turn
    FAILED_TO_RUN.

    Only the lifecycle fields change; the stored report (the last completed run)
    stays readable, and ``run_id`` is preserved so a retired attempt that was
    merely slow can still land its fenced completion (the self-heal). The
    deadline is compared with statement time, mirroring the mark's guard, so a
    scope re-marked concurrently is never retired. Returns the number of rows
    retired.
    """
    stmt = (
        update(CredentialCapabilityReportRow)
        .where(
            CredentialCapabilityReportRow.source == source,
            CredentialCapabilityReportRow.run_status
            == CapabilityReportRunStatus.RUNNING,
            _RUN_DEADLINE_PASSED,
        )
        .values(
            run_status=CapabilityReportRunStatus.FAILED_TO_RUN,
            time_updated=func.statement_timestamp(),
        )
        .returning(CredentialCapabilityReportRow.run_id)
    )
    retired = [run_id for run_id in db_session.scalars(stmt).all() if run_id]
    _end_check_runs(
        db_session,
        retired,
        status=CapabilityCheckRunStatus.FAILED_TO_RUN,
        error_message=STALE_RUN_ERROR,
    )
    return len(retired)


def get_latest_capability_check_run_time(
    db_session: Session, credential_id: int, connector_id: int
) -> datetime | None:
    """When the scope's checks last started, for the check schedule."""
    return db_session.scalar(
        select(func.max(CapabilityCheckRun.time_created)).where(
            CapabilityCheckRun.credential_id == credential_id,
            CapabilityCheckRun.connector_id == connector_id,
        )
    )


def get_capability_report_row(
    db_session: Session,
    credential_id: int,
    connector_id: int | None,
) -> CredentialCapabilityReportRow | None:
    """Returns the scope's row; it is the latest report by construction."""
    stmt = select(CredentialCapabilityReportRow).where(
        CredentialCapabilityReportRow.credential_id == credential_id
    )
    if connector_id is None:
        stmt = stmt.where(CredentialCapabilityReportRow.connector_id.is_(None))
    else:
        stmt = stmt.where(CredentialCapabilityReportRow.connector_id == connector_id)
    return db_session.scalars(stmt).one_or_none()


def get_capability_report_rows_by_pair_keys(
    db_session: Session,
    keys: list[tuple[int, int]],
) -> dict[tuple[int, int], CredentialCapabilityReportRow]:
    """Returns connector-scoped report rows keyed by ``(credential_id, connector_id)``."""
    if not keys:
        return {}
    rows = db_session.scalars(
        select(CredentialCapabilityReportRow).where(
            tuple_(
                CredentialCapabilityReportRow.credential_id,
                CredentialCapabilityReportRow.connector_id,
            ).in_(keys)
        )
    ).all()
    return {
        (row.credential_id, row.connector_id): row
        for row in rows
        if row.connector_id is not None
    }


def get_connector_configs_by_ids(
    db_session: Session,
    connector_ids: list[int],
) -> dict[int, dict[str, Any]]:
    """Returns ``connector_specific_config`` per connector ID in one query."""
    if not connector_ids:
        return {}
    rows = db_session.execute(
        select(Connector.id, Connector.connector_specific_config).where(
            Connector.id.in_(connector_ids)
        )
    )
    return dict(rows.tuples().all())


def get_capability_report_rows_for_source(
    db_session: Session,
    source: DocumentSource,
) -> list[CredentialCapabilityReportRow]:
    """Returns every report row for a source, most recently updated first."""
    stmt = (
        select(CredentialCapabilityReportRow)
        .where(CredentialCapabilityReportRow.source == source)
        # ``id`` breaks timestamp ties deterministically.
        .order_by(
            CredentialCapabilityReportRow.time_updated.desc(),
            CredentialCapabilityReportRow.id.desc(),
        )
    )
    return list(db_session.scalars(stmt).all())


def delete_capability_check_runs_older_than(
    db_session: Session, retain_for: timedelta
) -> int:
    """Deletes finished check runs that ended more than ``retain_for`` ago and
    returns how many. A run still going is kept whatever its age, so the sweep
    never races its terminal write, and so is each scope's newest run, which
    the check schedule reads. Commits."""
    newest_per_scope = select(func.max(CapabilityCheckRun.id)).group_by(
        CapabilityCheckRun.credential_id, CapabilityCheckRun.connector_id
    )
    result = db_session.execute(
        delete(CapabilityCheckRun).where(
            CapabilityCheckRun.status != CapabilityCheckRunStatus.RUNNING,
            CapabilityCheckRun.time_finished < func.now() - retain_for,
            CapabilityCheckRun.id.not_in(newest_per_scope),
        )
    )
    db_session.commit()
    return int(result.rowcount)  # ty: ignore[unresolved-attribute]
