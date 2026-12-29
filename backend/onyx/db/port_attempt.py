"""DB helpers for the reindexing port-attempt lifecycle.

One PortAttempt per (cc_pair, FUTURE SearchSettings) drives the backlog port.
The partial-unique index `ix_port_attempt_active_unique` guarantees at most one
active (NOT_STARTED / IN_PROGRESS) attempt per pair; terminal rows accumulate as
history. Nothing here enqueues celery work — that is the caller's job.
"""

from collections.abc import Collection
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import ColumnElement, and_, exists, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from onyx.configs.app_configs import MAX_CONSECUTIVE_PORT_FAILURES_BEFORE_PAUSE
from onyx.db.connector_credential_pair import (
    fetch_indexable_standard_connector_credential_pair_ids,
)
from onyx.db.enums import IndexModelStatus, PortAttemptStatus, SwitchoverType
from onyx.db.models import ConnectorCredentialPair, PortAttempt, SearchSettings, User
from onyx.db.user_file import fetch_port_scope_user_ids
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

PortScope = Literal["connector", "user_file"]
# The order in which a cancel locks both.
_PORT_SCOPES: tuple[PortScope, ...] = ("connector", "user_file")

_ACTIVE_STATUSES = [PortAttemptStatus.NOT_STARTED, PortAttemptStatus.IN_PROGRESS]


def _scope_where(
    cc_pair_id: int | None, port_user_id: UUID | None
) -> ColumnElement[bool]:
    """Exactly-one-scope filter for the lifecycle helpers; raises if both/neither set."""
    if (cc_pair_id is None) == (port_user_id is None):
        raise ValueError("exactly one of cc_pair_id / port_user_id must be set")
    if cc_pair_id is not None:
        return PortAttempt.cc_pair_id == cc_pair_id
    return PortAttempt.port_user_id == port_user_id


# States check_for_port won't create a further attempt for; anything else
# (none / active / FAILED) is still pending work.
_SETTLED_STATUSES = frozenset({PortAttemptStatus.SUCCESS, PortAttemptStatus.CANCELED})

# How many recent attempts the same-cursor streak query reads. Must cover BOTH consumers
# of that streak: retry backoff (caps ~9 at the 30s base / 1h cap) and the auto-pause gate
# (fires at MAX_CONSECUTIVE_PORT_FAILURES_BEFORE_PAUSE). Taking the max means a pause
# threshold above the backoff window still fires -- a fixed 10 would silently never pause.
_MAX_TRACKED_FAILED_RETRIES = max(10, MAX_CONSECUTIVE_PORT_FAILURES_BEFORE_PAUSE)


def _get_locked(db_session: Session, port_attempt_id: int) -> PortAttempt:
    """Row-locked fetch (SELECT ... FOR UPDATE) so status transitions serialize —
    the port task and the stall watchdog can race to close the same attempt.
    Mirrors the index_attempt.py transition helpers."""
    attempt = db_session.execute(
        select(PortAttempt).where(PortAttempt.id == port_attempt_id).with_for_update()
    ).scalar_one_or_none()
    if attempt is None:
        raise ValueError(f"PortAttempt {port_attempt_id} not found")
    return attempt


def create_port_attempt(
    db_session: Session,
    cc_pair_id: int | None,
    search_settings_id: int,
    celery_task_id: str | None = None,
    resume_from_doc_id: str | None = None,
    up_to_doc_id: str | None = None,
    *,
    port_user_id: UUID | None = None,
) -> PortAttempt:
    """Create a NOT_STARTED attempt for exactly one scope (connector `cc_pair_id`
    or user `port_user_id`). Raises IntegrityError (the scope's active-unique
    index) if an active attempt already exists for that scope.

    `resume_from_doc_id` seeds the cursor so the run continues `WHERE
    document_id > resume_from_doc_id` — used when rescheduling a FAILED attempt.
    `up_to_doc_id` is the snapshot upper bound, carried across resumes.
    """
    _scope_where(cc_pair_id, port_user_id)
    attempt = PortAttempt(
        cc_pair_id=cc_pair_id,
        port_user_id=port_user_id,
        search_settings_id=search_settings_id,
        status=PortAttemptStatus.NOT_STARTED,
        celery_task_id=celery_task_id,
        last_processed_doc_id=resume_from_doc_id,
        up_to_doc_id=up_to_doc_id,
    )
    db_session.add(attempt)
    try:
        db_session.commit()
    except Exception:
        # The active-unique index violation (expected on a race) leaves the
        # session in a failed transaction; roll back so the caller's session is
        # usable, then re-raise.
        db_session.rollback()
        raise
    return attempt


def lock_port_scope__no_commit(db_session: Session, scope: PortScope) -> None:
    """Hold the right to start attempts in the scope until the commit or rollback.

    The scheduler and a finished unit can both start the next unit. Without the lock,
    both can count a free slot and exceed the cap together. A cancel takes it too, so
    that no attempt for the canceled settings starts after it."""
    db_session.execute(
        select(
            func.pg_advisory_xact_lock(
                func.hashtextextended(
                    f"port_attempt_start:{get_current_tenant_id()}:{scope}", 0
                )
            )
        )
    )


def _settings_take_port_attempts(db_session: Session, search_settings_id: int) -> bool:
    """False after a cancel, a newer change or a swap. A change that is live before its
    copy ends (INSTANT) keeps its source and still takes attempts."""
    row = db_session.execute(
        select(SearchSettings.status, SearchSettings.port_backfill_source_id).where(
            SearchSettings.id == search_settings_id
        )
    ).one_or_none()
    return row is not None and (
        row.status == IndexModelStatus.FUTURE
        or (
            row.status == IndexModelStatus.PRESENT
            and row.port_backfill_source_id is not None
        )
    )


def create_port_attempt_below_cap(
    db_session: Session,
    cc_pair_id: int | None,
    search_settings_id: int,
    *,
    port_user_id: UUID | None,
    previous_attempt_id: int | None,
    resume_from_doc_id: str | None,
    up_to_doc_id: str | None,
    cap: int,
) -> PortAttempt | None:
    """`create_port_attempt`, or None when the scope is at its cap, the unit has a
    newer attempt than `previous_attempt_id`, or the settings are no longer a target."""
    scope: PortScope = "connector" if port_user_id is None else "user_file"
    try:
        lock_port_scope__no_commit(db_session, scope)
        latest = get_latest_port_attempt(
            db_session, cc_pair_id, search_settings_id, port_user_id=port_user_id
        )
        refused = (
            (latest.id if latest else None) != previous_attempt_id
            or not _settings_take_port_attempts(db_session, search_settings_id)
            or count_active_port_attempts(db_session, search_settings_id, scope=scope)
            >= cap
        )
    except Exception:
        # The caller goes on with this session.
        db_session.rollback()
        raise
    if refused:
        db_session.rollback()
        return None
    return create_port_attempt(
        db_session,
        cc_pair_id,
        search_settings_id,
        resume_from_doc_id=resume_from_doc_id,
        up_to_doc_id=up_to_doc_id,
        port_user_id=port_user_id,
    )


def get_port_attempt(db_session: Session, port_attempt_id: int) -> PortAttempt | None:
    return db_session.get(PortAttempt, port_attempt_id)


def get_active_port_attempt(
    db_session: Session,
    cc_pair_id: int | None,
    search_settings_id: int,
    *,
    port_user_id: UUID | None = None,
) -> PortAttempt | None:
    """The single active (NOT_STARTED / IN_PROGRESS) attempt for the scope, if any."""
    return db_session.execute(
        select(PortAttempt).where(
            _scope_where(cc_pair_id, port_user_id),
            PortAttempt.search_settings_id == search_settings_id,
            PortAttempt.status.in_(_ACTIVE_STATUSES),
        )
    ).scalar_one_or_none()


def get_cc_pair_id_without_port_attempt(
    db_session: Session, search_settings_id: int, cc_pair_ids: Collection[int]
) -> int | None:
    """One of `cc_pair_ids` that no port attempt for these settings has started to copy."""
    attempted = set(
        db_session.scalars(
            select(PortAttempt.cc_pair_id).where(
                PortAttempt.search_settings_id == search_settings_id,
                PortAttempt.cc_pair_id.isnot(None),
            )
        )
    )
    return next(
        (cc_pair_id for cc_pair_id in cc_pair_ids if cc_pair_id not in attempted), None
    )


def count_active_port_attempts(
    db_session: Session,
    search_settings_id: int,
    scope: PortScope = "connector",
) -> int:
    """Active (NOT_STARTED / IN_PROGRESS) attempts for a settings within one scope.
    check_for_port caps new attempt creation on this so the port doesn't starve live
    indexing. Scope-filtered so the connector and user-file caps stay independent."""
    scope_filter = (
        PortAttempt.cc_pair_id.isnot(None)
        if scope == "connector"
        else PortAttempt.port_user_id.isnot(None)
    )
    return db_session.execute(
        select(func.count())
        .select_from(PortAttempt)
        .where(
            PortAttempt.search_settings_id == search_settings_id,
            PortAttempt.status.in_(_ACTIVE_STATUSES),
            scope_filter,
        )
    ).scalar_one()


def has_active_port_attempts(db_session: Session, search_settings_id: int) -> bool:
    """True if any attempt for this settings is still active (NOT_STARTED / IN_PROGRESS),
    either scope. Gates reclaiming a reverted/superseded FUTURE's index: cancel only FLAGS
    in-progress attempts (they self-ack at their next batch boundary), so dropping the index
    first could race a lagging write. A dead worker is terminalized by the stall watchdog, so
    this can't wedge cleanup."""
    return bool(
        db_session.execute(
            select(
                exists().where(
                    PortAttempt.search_settings_id == search_settings_id,
                    PortAttempt.status.in_(_ACTIVE_STATUSES),
                )
            )
        ).scalar()
    )


def _latest_port_status_by_user(
    db_session: Session,
    search_settings_id: int,
    user_ids: Collection[UUID],
) -> dict[UUID, PortAttemptStatus]:
    """Latest attempt status per user for the settings, in one DISTINCT ON pass (no
    per-user N+1). Users with no attempt are absent. Shared by the pending-work +
    swap-gate helpers so the distinct/tiebreaker contract lives in one place."""
    if not user_ids:
        return {}
    return {
        user_id: status
        for user_id, status in db_session.execute(
            select(PortAttempt.port_user_id, PortAttempt.status)
            .where(
                PortAttempt.search_settings_id == search_settings_id,
                PortAttempt.port_user_id.in_(user_ids),
            )
            .distinct(PortAttempt.port_user_id)
            .order_by(
                PortAttempt.port_user_id,
                PortAttempt.time_created.desc(),
                PortAttempt.id.desc(),
            )
        )
        if user_id is not None
    }


def _latest_port_status_by_cc_pair(
    db_session: Session,
    search_settings_id: int,
    cc_pair_ids: Collection[int],
) -> dict[int, PortAttemptStatus]:
    """Latest attempt status per cc_pair (connector twin of _latest_port_status_by_user);
    cc_pairs with no attempt are absent."""
    if not cc_pair_ids:
        return {}
    return {
        cc_pair_id: status
        for cc_pair_id, status in db_session.execute(
            select(PortAttempt.cc_pair_id, PortAttempt.status)
            .where(
                PortAttempt.search_settings_id == search_settings_id,
                PortAttempt.cc_pair_id.in_(cc_pair_ids),
            )
            .distinct(PortAttempt.cc_pair_id)
            .order_by(
                PortAttempt.cc_pair_id,
                PortAttempt.time_created.desc(),
                PortAttempt.id.desc(),
            )
        )
        if cc_pair_id is not None
    }


def _reindex_port_scope(
    db_session: Session, search_settings_id: int
) -> tuple[list[int], list[UUID]]:
    """cc_pairs + users the port processes for this FUTURE settings (active-only iff
    ACTIVE_ONLY switchover). Shared so progress counts and error rows can't drift."""
    settings = db_session.get(SearchSettings, search_settings_id)
    active_only = (
        settings is not None and settings.switchover_type == SwitchoverType.ACTIVE_ONLY
    )
    cc_pair_ids = fetch_indexable_standard_connector_credential_pair_ids(
        db_session, active_cc_pairs_only=active_only
    )
    user_ids = fetch_port_scope_user_ids(db_session)
    return cc_pair_ids, user_ids


def connector_ports_complete(
    db_session: Session, search_settings_id: int, cc_pair_ids: Collection[int]
) -> bool:
    """True once the latest port attempt of every cc_pair is SUCCESS. A cc_pair with
    no attempt, or with an active, FAILED or PAUSED latest attempt, is not complete."""
    if not cc_pair_ids:
        return True
    latest = _latest_port_status_by_cc_pair(db_session, search_settings_id, cc_pair_ids)
    return all(
        latest.get(cc_pair_id) == PortAttemptStatus.SUCCESS
        for cc_pair_id in cc_pair_ids
    )


def reindex_finalizing(db_session: Session, future: SearchSettings | None) -> bool:
    """The finalizing phase of a port-flow reindex: every connector's port is SUCCESS
    and only the FUTURE index attempts still have to catch up on documents indexed
    during the port. The indexing scheduler puts them first in this phase. INSTANT
    swaps before the port, so it has no such phase."""
    if (
        future is None
        or future.status != IndexModelStatus.FUTURE
        or not future.use_port_flow
        or future.switchover_type == SwitchoverType.INSTANT
    ):
        return False
    cc_pair_ids, _ = _reindex_port_scope(db_session, future.id)
    return connector_ports_complete(db_session, future.id, cc_pair_ids)


class ReindexProgressCounts(BaseModel):
    """Combined connector + user-file port progress; buckets partition `total`."""

    total: int
    waiting: int
    in_progress: int
    completed: int
    failed: int
    paused: int


def get_reindex_progress_counts(
    db_session: Session, search_settings_id: int
) -> ReindexProgressCounts:
    """Bucket each in-scope entity (both scopes) by its latest PortAttempt. No attempt /
    NOT_STARTED / CANCELED → waiting; an auto-paused unit is its own `paused` bucket.
    Buckets partition `total`."""
    cc_pair_ids, user_ids = _reindex_port_scope(db_session, search_settings_id)
    total = len(cc_pair_ids) + len(user_ids)

    statuses = [
        *_latest_port_status_by_cc_pair(
            db_session, search_settings_id, cc_pair_ids
        ).values(),
        *_latest_port_status_by_user(db_session, search_settings_id, user_ids).values(),
    ]
    in_progress = sum(1 for s in statuses if s == PortAttemptStatus.IN_PROGRESS)
    completed = sum(1 for s in statuses if s == PortAttemptStatus.SUCCESS)
    failed = sum(1 for s in statuses if s == PortAttemptStatus.FAILED)
    paused = sum(1 for s in statuses if s == PortAttemptStatus.PAUSED)

    return ReindexProgressCounts(
        total=total,
        waiting=max(0, total - in_progress - completed - failed - paused),
        in_progress=in_progress,
        completed=completed,
        failed=failed,
        paused=paused,
    )


class ReindexErrorRow(BaseModel):
    """A port unit needing attention (FAILED or PAUSED) for the modal; exactly one of
    cc_pair_id / user_id set, name = connector name or user email. `paused` = Resume-able."""

    scope: PortScope
    cc_pair_id: int | None
    user_id: UUID | None
    name: str
    error_msg: str | None
    paused: bool


def get_reindex_error_rows(
    db_session: Session, search_settings_id: int
) -> list[ReindexErrorRow]:
    """In-scope entities (both scopes) whose latest port attempt is FAILED (auto-retrying)
    or PAUSED (awaiting operator Resume), with name + error_msg. Same scope/latest-per-entity
    as get_reindex_progress_counts's `failed` + `paused` buckets."""
    cc_pair_ids, user_ids = _reindex_port_scope(db_session, search_settings_id)

    rows: list[ReindexErrorRow] = []

    if cc_pair_ids:
        for cc_pair_id, name, status, error_msg in db_session.execute(
            select(
                PortAttempt.cc_pair_id,
                ConnectorCredentialPair.name,
                PortAttempt.status,
                PortAttempt.error_msg,
            )
            .join(
                ConnectorCredentialPair,
                PortAttempt.cc_pair_id == ConnectorCredentialPair.id,
            )
            .where(
                PortAttempt.search_settings_id == search_settings_id,
                PortAttempt.cc_pair_id.in_(cc_pair_ids),
            )
            .distinct(PortAttempt.cc_pair_id)
            .order_by(
                PortAttempt.cc_pair_id,
                PortAttempt.time_created.desc(),
                PortAttempt.id.desc(),
            )
        ):
            if status in (PortAttemptStatus.FAILED, PortAttemptStatus.PAUSED):
                rows.append(
                    ReindexErrorRow(
                        scope="connector",
                        cc_pair_id=cc_pair_id,
                        user_id=None,
                        name=name,
                        error_msg=error_msg,
                        paused=status == PortAttemptStatus.PAUSED,
                    )
                )

    if user_ids:
        for user_id, email, status, error_msg in db_session.execute(
            select(  # ty: ignore[no-matching-overload]
                PortAttempt.port_user_id,
                User.email,
                PortAttempt.status,
                PortAttempt.error_msg,
            )
            .join(User, PortAttempt.port_user_id == User.id)
            .where(
                PortAttempt.search_settings_id == search_settings_id,
                PortAttempt.port_user_id.in_(user_ids),
            )
            .distinct(PortAttempt.port_user_id)
            .order_by(
                PortAttempt.port_user_id,
                PortAttempt.time_created.desc(),
                PortAttempt.id.desc(),
            )
        ):
            if status in (PortAttemptStatus.FAILED, PortAttemptStatus.PAUSED):
                rows.append(
                    ReindexErrorRow(
                        scope="user_file",
                        cc_pair_id=None,
                        user_id=user_id,
                        name=email,
                        error_msg=error_msg,
                        paused=status == PortAttemptStatus.PAUSED,
                    )
                )

    return rows


def _user_file_port_has_pending_work(
    db_session: Session, search_settings_id: int
) -> bool:
    """True while some portable user's backlog port hasn't settled. This drives the
    INSTANT source-pin, so it tracks ONLY the port (the sole reader of the source index).

    User-set-aware, not existing-row-aware (mirrors the connector term): a cap-deferred
    user has no row yet but still needs a port, so key off portable-users minus settled
    — the row-aware form reintroduces the fixed cap-predicate stall. Users have no
    paused concept, so the set is switchover-agnostic.

    Deliberately NOT gated on secondary_reconcile_pending: that flag is drained by the
    reconciler (which writes the promoted index from blob/DB, never the source), so it
    must not pin the source — it gates the non-INSTANT swap instead (_port_swap_ready).
    """
    portable_users = set(fetch_port_scope_user_ids(db_session))
    if not portable_users:
        return False
    latest = _latest_port_status_by_user(db_session, search_settings_id, portable_users)
    settled_users = {u for u, s in latest.items() if s in _SETTLED_STATUSES}
    return bool(portable_users - settled_users)


def port_backfill_has_pending_work(
    db_session: Session, search_settings_id: int
) -> bool:
    """True while some in-scope cc_pair lacks a settled port attempt, so check_for_port
    keeps targeting a promoted (INSTANT) PRESENT until every cc_pair is ported.

    Cc_pair-aware, not existing-row-aware: MAX_CONCURRENT_PORT_ATTEMPTS defers cc_pairs to
    later ticks, so all-terminal *existing* rows != done — un-attempted cc_pairs still
    need one. Checking only existing rows let the first fast batch's SUCCESS strand the
    rest, leaving the live index incomplete. Scope + _SETTLED_STATUSES match check_for_port
    so this never reports pending for a cc_pair it won't act on.
    """
    # user-file scope first, so a zero-connector tenant still gates on user files
    if _user_file_port_has_pending_work(db_session, search_settings_id):
        return True
    settings = db_session.get(SearchSettings, search_settings_id)
    active_only = (
        settings is not None and settings.switchover_type == SwitchoverType.ACTIVE_ONLY
    )
    in_scope_cc_pair_ids = fetch_indexable_standard_connector_credential_pair_ids(
        db_session, active_cc_pairs_only=active_only
    )
    if not in_scope_cc_pair_ids:
        return False
    settled_cc_pairs = {
        cc_pair_id
        for cc_pair_id, status in _latest_port_status_by_cc_pair(
            db_session, search_settings_id, in_scope_cc_pair_ids
        ).items()
        if status in _SETTLED_STATUSES
    }
    return bool(set(in_scope_cc_pair_ids) - settled_cc_pairs)


def latest_port_bounds_by_user(
    db_session: Session,
    search_settings_id: int,
    user_ids: Collection[UUID],
) -> dict[UUID, str | None]:
    """Maps each user to the `up_to_doc_id` of their latest port attempt.

    Users with no attempt on these settings are left out.
    """
    if not user_ids:
        return {}
    return {
        user_id: up_to_doc_id
        for user_id, up_to_doc_id in db_session.execute(
            select(PortAttempt.port_user_id, PortAttempt.up_to_doc_id)
            .where(
                PortAttempt.search_settings_id == search_settings_id,
                PortAttempt.port_user_id.in_(user_ids),
            )
            .distinct(PortAttempt.port_user_id)
            .order_by(
                PortAttempt.port_user_id,
                PortAttempt.time_created.desc(),
                PortAttempt.id.desc(),
            )
        )
        if user_id is not None
    }


def all_user_scopes_ported(
    db_session: Session, search_settings_id: int, user_ids: list[UUID]
) -> bool:
    """True iff every user in `user_ids` has a SETTLED latest attempt for the settings —
    the user-scope swap-gate check. An active or FAILED latest attempt (or none) fails
    the gate. CANCELED counts as settled (matching the scheduler + pending-work) — else a
    canceled required user deadlocks the swap, waiting on a SUCCESS no tick produces."""
    if not user_ids:
        return True
    latest = _latest_port_status_by_user(db_session, search_settings_id, user_ids)
    settled = {u for u, s in latest.items() if s in _SETTLED_STATUSES}
    return set(user_ids) <= settled


def is_active_port_backfill_source(
    db_session: Session, source_settings_id: int
) -> bool:
    """True if a promoted settings is still backfilling its port FROM this index —
    i.e. the old index must not be deleted yet (the port still reads it)."""
    backfilling_ids = (
        db_session.execute(
            select(SearchSettings.id).where(
                SearchSettings.port_backfill_source_id == source_settings_id
            )
        )
        .scalars()
        .all()
    )
    return any(
        port_backfill_has_pending_work(db_session, sid) for sid in backfilling_ids
    )


def get_port_attempts_for_future(
    db_session: Session, search_settings_id: int
) -> list[PortAttempt]:
    """All attempts (any status) for a FUTURE, newest first."""
    return list(
        db_session.execute(
            select(PortAttempt)
            .where(PortAttempt.search_settings_id == search_settings_id)
            .order_by(PortAttempt.time_created.desc())
        )
        .scalars()
        .all()
    )


def get_latest_port_attempt(
    db_session: Session,
    cc_pair_id: int | None,
    search_settings_id: int,
    *,
    port_user_id: UUID | None = None,
) -> PortAttempt | None:
    """The most recent attempt (any status) for a (scope, FUTURE). The watchdog
    reads its status/cursor to decide whether to skip (SUCCESS/CANCELED) or
    reschedule resuming the cursor (FAILED)."""
    return (
        db_session.execute(
            select(PortAttempt)
            .where(
                _scope_where(cc_pair_id, port_user_id),
                PortAttempt.search_settings_id == search_settings_id,
            )
            .order_by(PortAttempt.time_created.desc())
        )
        .scalars()
        .first()
    )


def count_consecutive_failed_port_attempts_no_progress(
    db_session: Session,
    cc_pair_id: int | None,
    search_settings_id: int,
    *,
    port_user_id: UUID | None = None,
) -> int:
    """Length of the trailing run of FAILED attempts stuck at the SAME cursor (no
    docs ported since). A durably-erroring port fails repeatedly at one cursor, so
    this grows and drives retry backoff; a port that merely stall-yields advances
    the cursor each cycle, so the streak stays ~1 and it is not throttled."""
    recent = (
        db_session.execute(
            select(PortAttempt)
            .where(
                _scope_where(cc_pair_id, port_user_id),
                PortAttempt.search_settings_id == search_settings_id,
            )
            .order_by(PortAttempt.time_created.desc())
            .limit(_MAX_TRACKED_FAILED_RETRIES)
        )
        .scalars()
        .all()
    )
    if not recent or recent[0].status != PortAttemptStatus.FAILED:
        return 0
    stuck_cursor = recent[0].last_processed_doc_id
    streak = 0
    for attempt in recent:
        if (
            attempt.status != PortAttemptStatus.FAILED
            or attempt.last_processed_doc_id != stuck_cursor
        ):
            break
        streak += 1
    return streak


def any_future_port_in_progress(db_session: Session) -> bool:
    """True if any PortAttempt against a FUTURE SearchSettings is active
    (NOT_STARTED / IN_PROGRESS). The document index sync producer drops deferred-doc syncs
    to LOW priority while a port runs so they don't starve normal needs_sync work."""
    stmt = select(
        exists()
        .where(PortAttempt.search_settings_id == SearchSettings.id)
        .where(SearchSettings.status == IndexModelStatus.FUTURE)
        .where(PortAttempt.status.in_(_ACTIVE_STATUSES))
    )
    return bool(db_session.execute(stmt).scalar())


def get_stale_in_progress_port_attempts(
    db_session: Session, stale_before: datetime
) -> list[PortAttempt]:
    """All IN_PROGRESS attempts (any FUTURE) with no progress since `stale_before`
    (last_progress_time older, or unset and started before it) — a dead/self-yielded
    worker. Not scoped to a settings id: superseded/promoted FUTUREs drop out of the
    current port target but keep dead attempts the watchdog must still fail."""
    return list(
        db_session.execute(
            select(PortAttempt).where(
                PortAttempt.status == PortAttemptStatus.IN_PROGRESS,
                or_(
                    PortAttempt.last_progress_time < stale_before,
                    and_(
                        PortAttempt.last_progress_time.is_(None),
                        PortAttempt.time_started < stale_before,
                    ),
                ),
            )
        )
        .scalars()
        .all()
    )


def mark_port_in_progress(
    db_session: Session, port_attempt_id: int, celery_task_id: str | None = None
) -> bool:
    """Flip NOT_STARTED -> IN_PROGRESS, returning True. Returns False (no change) for
    any other status under the row lock: a terminal row (a supersede/cancel that
    landed during startup), or an already-IN_PROGRESS row (a re-dispatched duplicate —
    a second concurrent writer would let one worker's cancel-ack unblock deletion
    while the other writes). A resume is always a fresh attempt id, so requiring
    NOT_STARTED rejects nothing valid."""
    try:
        attempt = _get_locked(db_session, port_attempt_id)
        if attempt.status != PortAttemptStatus.NOT_STARTED:
            db_session.rollback()
            return False
        attempt.status = PortAttemptStatus.IN_PROGRESS
        attempt.time_started = func.now()
        attempt.last_progress_time = func.now()
        if celery_task_id is not None:
            attempt.celery_task_id = celery_task_id
        db_session.commit()
        return True
    except Exception:
        db_session.rollback()
        raise


def fail_unstarted_port_attempt(
    db_session: Session, port_attempt_id: int, error_msg: str
) -> bool:
    """Flip NOT_STARTED -> FAILED, returning True. Any other status is left alone, so
    a duplicate task cannot fail an attempt that another worker already claimed."""
    try:
        attempt = _get_locked(db_session, port_attempt_id)
        if attempt.status != PortAttemptStatus.NOT_STARTED:
            db_session.rollback()
            return False
        attempt.status = PortAttemptStatus.FAILED
        attempt.time_completed = func.now()
        attempt.error_msg = error_msg
        db_session.commit()
        return True
    except Exception:
        db_session.rollback()
        raise


def commit_port_cursor(
    db_session: Session,
    port_attempt_id: int,
    last_processed_doc_id: str,
    docs_ported: int,
) -> bool:
    """Per-batch durability point: advance the resume cursor + progress clock. Returns
    False without writing if the attempt is at rest under the lock (terminal, or a
    paused row a wedged worker still holds) so it can't write behind cleanup or revive
    a paused row."""
    try:
        attempt = _get_locked(db_session, port_attempt_id)
        if attempt.status.is_resting():
            db_session.rollback()
            return False
        attempt.last_processed_doc_id = last_processed_doc_id
        attempt.docs_ported = docs_ported
        attempt.last_progress_time = func.now()
        db_session.commit()
        return True
    except Exception:
        db_session.rollback()
        raise


def touch_port_progress(db_session: Session, port_attempt_id: int) -> None:
    """Per-page heartbeat: bump last_progress_time (no cursor change) so the stall
    watchdog can tell an active port from a dead/yielded one. Unlocked — a racing
    terminal write just costs a redundant bump."""
    try:
        db_session.execute(
            update(PortAttempt)
            .where(PortAttempt.id == port_attempt_id)
            .values(last_progress_time=func.now())
        )
        db_session.commit()
    except Exception:
        db_session.rollback()
        raise


def pause_port_attempt(db_session: Session, port_attempt_id: int) -> bool:
    """Flip a FAILED attempt to PAUSED (auto-pause); returns True if it flipped.

    Acts only while the status is still FAILED, so a resume or cancel that already moved
    the row wins (no-op). Can't reuse mark_port_terminal here:
    it refuses to change an already-terminal row -- and FAILED is terminal, so it would
    silently do nothing. Leaves last_processed_doc_id (resume cursor) and error_msg (shown
    to the operator) untouched."""
    try:
        attempt = _get_locked(db_session, port_attempt_id)
        if attempt.status != PortAttemptStatus.FAILED:
            db_session.rollback()
            return False
        attempt.status = PortAttemptStatus.PAUSED
        attempt.time_completed = func.now()
        db_session.commit()
        return True
    except Exception:
        db_session.rollback()
        raise


def resume_paused_port_attempt(
    db_session: Session,
    *,
    cc_pair_id: int | None,
    port_user_id: UUID | None,
    search_settings_id: int,
) -> PortAttempt | None:
    """Operator Resume: if the scope's latest attempt is still PAUSED, mint a fresh
    NOT_STARTED resuming from its cursor. The PAUSED row stays as history — it's a streak
    barrier, so the resumed unit gets a fresh failure budget before it can re-pause.

    Returns the new attempt, or None when there is nothing to resume: the latest isn't
    PAUSED (a racing resume/supersede moved it), the FUTURE is no longer the port target, or
    a concurrent resume already created the active attempt (active-unique IntegrityError).
    Holds the row lock on the PAUSED row across the insert so concurrent resumes serialize
    — whichever locks first wins; the other sees a newer latest under the lock and no-ops."""
    # Local imports break the port_attempt <-> search_settings cycle (search_settings
    # lazily imports this module).
    from onyx.db.port_orphan_candidate import port_target_settings_id
    from onyx.db.search_settings import (
        get_current_search_settings,
        get_secondary_search_settings,
    )

    _scope_where(cc_pair_id, port_user_id)
    latest = get_latest_port_attempt(
        db_session, cc_pair_id, search_settings_id, port_user_id=port_user_id
    )
    if latest is None or latest.status != PortAttemptStatus.PAUSED:
        return None
    try:
        lock_port_scope__no_commit(
            db_session, "connector" if port_user_id is None else "user_file"
        )
        locked = _get_locked(db_session, latest.id)
        current_latest = get_latest_port_attempt(
            db_session, cc_pair_id, search_settings_id, port_user_id=port_user_id
        )
        if (
            locked.status != PortAttemptStatus.PAUSED
            or current_latest is None
            or current_latest.id != locked.id
        ):
            db_session.rollback()
            return None
        target_id = port_target_settings_id(
            get_current_search_settings(db_session),
            get_secondary_search_settings(db_session),
        )
        if target_id != search_settings_id:
            db_session.rollback()
            return None
        fresh = PortAttempt(
            cc_pair_id=cc_pair_id,
            port_user_id=port_user_id,
            search_settings_id=search_settings_id,
            status=PortAttemptStatus.NOT_STARTED,
            last_processed_doc_id=locked.last_processed_doc_id,
            up_to_doc_id=locked.up_to_doc_id,
        )
        db_session.add(fresh)
        db_session.commit()
        return fresh
    except IntegrityError:
        db_session.rollback()
        return None
    except Exception:
        db_session.rollback()
        raise


def request_port_cancel(db_session: Session, port_attempt_id: int) -> None:
    """Ask a port to stop so a waiter (connector deletion) can be the last writer.
    Under the row lock (serializes vs mark_port_in_progress):
      - NOT_STARTED: cancel outright. Must terminalize, not just flag: a NOT_STARTED
        attempt is invisible to the stall watchdog and isn't re-enqueued once the
        cc_pair is DELETING, so a flag alone would wedge the waiter forever.
      - IN_PROGRESS: flag only; the task acks (-> CANCELED) after its last write.
      - terminal: no-op.
    Idempotent."""
    try:
        attempt = _get_locked(db_session, port_attempt_id)
        if attempt.status.is_terminal():
            db_session.rollback()
            return
        if attempt.status == PortAttemptStatus.NOT_STARTED:
            attempt.status = PortAttemptStatus.CANCELED
            attempt.time_completed = func.now()
        else:  # IN_PROGRESS
            attempt.cancel_requested = True
        db_session.commit()
    except Exception:
        db_session.rollback()
        raise


def mark_port_terminal(
    db_session: Session,
    port_attempt_id: int,
    status: PortAttemptStatus,
    error_msg: str | None = None,
) -> None:
    if not status.is_terminal():
        raise ValueError(f"Expected a terminal port status, got {status.value}")

    try:
        attempt = _get_locked(db_session, port_attempt_id)
        if attempt.status.is_resting():
            # First terminal write wins (the row lock makes the watchdog-vs-task race
            # deterministic, so a late SUCCESS can't clobber a watchdog FAILED). PAUSED is
            # resting too: a wedged worker that un-wedges after its attempt was auto-paused
            # must NOT drive it back to SUCCESS/FAILED and silently unblock the swap — only
            # an operator Resume may move a PAUSED row (by minting a fresh attempt).
            logger.debug(
                "PortAttempt %s already resting (%s); ignoring %s",
                port_attempt_id,
                attempt.status.value,
                status.value,
            )
            db_session.rollback()
            return
        attempt.status = status
        attempt.time_completed = func.now()
        if error_msg is not None:
            attempt.error_msg = error_msg
        db_session.commit()
    except Exception:
        db_session.rollback()
        raise


def cancel_active_port_attempts(
    db_session: Session,
    search_settings_id: int,
    reason: str = "Canceled: superseded by a newer reindex",
) -> int:
    """Stop all active port attempts for a FUTURE (superseded/promoted by a swap),
    via the same two-phase cancel as request_port_cancel so a concurrently-waiting
    deletion stays the last writer: NOT_STARTED -> CANCELED, IN_PROGRESS -> flag (the
    task acks after its last write, rather than being terminalized mid-write here).
    Two scoped UPDATEs: an attempt flipping NOT_STARTED -> IN_PROGRESS between them is
    still caught by the second. Returns the number affected.

    Call it when the settings have their new status. The locks make a unit that is
    starting commit first, and it is then canceled here."""
    for scope in _PORT_SCOPES:
        lock_port_scope__no_commit(db_session, scope)
    not_started = db_session.execute(
        update(PortAttempt)
        .where(
            PortAttempt.search_settings_id == search_settings_id,
            PortAttempt.status == PortAttemptStatus.NOT_STARTED,
        )
        .values(
            status=PortAttemptStatus.CANCELED,
            time_completed=func.now(),
            error_msg=reason,
        )
    )
    in_progress = db_session.execute(
        update(PortAttempt)
        .where(
            PortAttempt.search_settings_id == search_settings_id,
            PortAttempt.status == PortAttemptStatus.IN_PROGRESS,
        )
        .values(cancel_requested=True)
    )
    db_session.commit()
    ns_count = not_started.rowcount  # ty: ignore[unresolved-attribute]
    ip_count = in_progress.rowcount  # ty: ignore[unresolved-attribute]
    return (ns_count or 0) + (ip_count or 0)
