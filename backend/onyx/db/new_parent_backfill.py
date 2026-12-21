"""The backfill that indexing and pruning queue for hierarchy parents that are
new on a cc-pair (see ``NewParentBackfillConnector``)."""

from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from onyx.db.backfill_models import (
    NEW_PARENT_BACKFILL_MAX_PARENTS,
    BackfillSpec,
    PendingBackfill,
)
from onyx.db.engine.time_utils import get_db_current_time
from onyx.db.enums import ConnectorCredentialPairStatus
from onyx.db.models import ConnectorCredentialPair

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def request_new_parent_backfill__no_commit(
    db_session: Session,
    connector_id: int,
    credential_id: int,
    parent_raw_node_ids: list[str],
) -> bool:
    """Queues a backfill of hierarchy parents that are new on the pair, over
    [indexing start, now] in DB time. The beat runs it as an edit's backfill.
    The parents join the newest request when it waits for its first attempt
    (``_waits_for_first_attempt``), and no request has more than
    ``NEW_PARENT_BACKFILL_MAX_PARENTS`` parents. False, with nothing written,
    when the pair is gone or being deleted, no complete run has linked its
    parents yet, or its indexing start is not in the past.

    The caller links the parents to the pair in this transaction, so it holds
    a key share lock on the pair's row, and a concurrent caller can hold one
    too. FOR NO KEY UPDATE passes those locks and still waits for the FOR
    UPDATE of an edit or of the beat. FOR UPDATE here would deadlock two
    callers."""
    cc_pair = db_session.execute(
        select(ConnectorCredentialPair)
        .where(
            ConnectorCredentialPair.connector_id == connector_id,
            ConnectorCredentialPair.credential_id == credential_id,
        )
        .with_for_update(key_share=True)
        # Read the locked row, not a stale copy from the identity map.
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if cc_pair is None or cc_pair.status == ConnectorCredentialPairStatus.DELETING:
        return False
    if not cc_pair.hierarchy_nodes_linked:
        return False
    now = get_db_current_time(db_session)
    indexing_start = cc_pair.connector.indexing_start
    if indexing_start is None:
        window_start = _EPOCH
    elif indexing_start.tzinfo is None:
        window_start = indexing_start.replace(tzinfo=timezone.utc)
    else:
        window_start = indexing_start
    if window_start >= now:
        return False
    pending_backfills = list(cc_pair.pending_backfills)
    parent_ids = sorted(set(parent_raw_node_ids))
    newest = pending_backfills[-1] if pending_backfills else None
    if newest is not None and _waits_for_first_attempt(newest, window_start):
        waiting_ids = newest.backfill.parent_raw_node_ids or []
        room = NEW_PARENT_BACKFILL_MAX_PARENTS - len(waiting_ids)
        parent_ids = [
            parent_id for parent_id in parent_ids if parent_id not in waiting_ids
        ]
        if room > 0 and parent_ids:
            pending_backfills[-1] = _new_parent_request(
                newest.request_id,
                # The DB time is the start of the transaction. A transaction
                # that started later can have queued the request first, and
                # the request must keep the window that it has.
                max(now, newest.requested_at, newest.backfill.window_end),
                window_start,
                [*waiting_ids, *parent_ids[:room]],
            )
            parent_ids = parent_ids[room:]
    pending_backfills.extend(
        _new_parent_request(
            uuid4(),
            now,
            window_start,
            parent_ids[first : first + NEW_PARENT_BACKFILL_MAX_PARENTS],
        )
        for first in range(0, len(parent_ids), NEW_PARENT_BACKFILL_MAX_PARENTS)
    )
    cc_pair.pending_backfills = pending_backfills
    return True


def _waits_for_first_attempt(pending: PendingBackfill, window_start: datetime) -> bool:
    """True for a backfill of new parents that has had no attempt and reads
    from ``window_start``. New parents join it, so a run that links thousands
    of channels adds one request for each
    ``NEW_PARENT_BACKFILL_MAX_PARENTS`` of them, not one for each channel."""
    return (
        pending.backfill.parent_raw_node_ids is not None
        and pending.attempt_id is None
        and not pending.failure_count
        and pending.backfill.window_start == window_start
    )


def _new_parent_request(
    request_id: UUID, now: datetime, window_start: datetime, parent_ids: list[str]
) -> PendingBackfill:
    return PendingBackfill(
        request_id=request_id,
        requested_at=now,
        backfill=BackfillSpec(
            window_start=window_start,
            window_end=now,
            parent_raw_node_ids=sorted(parent_ids),
        ),
    )


def mark_hierarchy_nodes_linked__no_commit(
    db_session: Session, cc_pair_id: int
) -> None:
    """Records that a complete index run linked the pair's hierarchy nodes.
    From then on, the first link of a parent shows that the parent is new."""
    db_session.execute(
        update(ConnectorCredentialPair)
        .where(
            ConnectorCredentialPair.id == cc_pair_id,
            ConnectorCredentialPair.hierarchy_nodes_linked.is_(False),
        )
        .values(hierarchy_nodes_linked=True)
    )
