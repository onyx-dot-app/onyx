"""The backfill that indexing and pruning queue for hierarchy parents that are
new on a cc-pair (see ``NewParentBackfillConnector``)."""

from datetime import datetime, timezone
from uuid import uuid4

from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from onyx.db.backfill_models import BackfillSpec, PendingBackfill
from onyx.db.engine.time_utils import get_db_current_time
from onyx.db.enums import ConnectorCredentialPairStatus, HierarchyNodeType
from onyx.db.models import ConnectorCredentialPair

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


class NewParentBackfill(BaseModel):
    """Asks ``persist_hierarchy_nodes_for_cc_pair`` to queue a backfill of the
    parents of ``node_type`` that it links to the pair for the first time."""

    node_type: HierarchyNodeType
    # The time from which the pair's update runs read such a parent. A parent
    # that the source created at or after it has no older documents. None
    # backfills every new parent.
    covered_from: datetime | None


def request_new_parent_backfill__no_commit(
    db_session: Session,
    connector_id: int,
    credential_id: int,
    parent_raw_node_ids: list[str],
) -> bool:
    """Queues a backfill of hierarchy parents that are new on the pair, over
    [indexing start, now] in DB time. The beat runs it as an edit's backfill.
    False, with nothing written, when the pair is gone or being deleted, no
    complete run has linked its parents yet, or its indexing start is not in
    the past.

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
    cc_pair.pending_backfills = [
        *cc_pair.pending_backfills,
        PendingBackfill(
            request_id=uuid4(),
            requested_at=now,
            backfill=BackfillSpec(
                window_start=window_start,
                window_end=now,
                parent_raw_node_ids=sorted(set(parent_raw_node_ids)),
            ),
        ),
    ]
    return True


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
