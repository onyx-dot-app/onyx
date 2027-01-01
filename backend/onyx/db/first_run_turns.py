"""Turns of first indexes on the docfetching slots."""

from datetime import timedelta
from enum import Enum

from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session, aliased

from onyx.connectors.models import InputType
from onyx.db.enums import ConnectorCredentialPairStatus, IndexingStatus
from onyx.db.index_attempt import mark_attempt_interrupted
from onyx.db.models import ConnectorCredentialPair, IndexAttempt
from onyx.db.search_settings import get_secondary_search_settings


class TurnState(str, Enum):
    KEEPS_SLOT = "keeps_slot"
    WAITS_FOR_BATCHES = "waits_for_batches"
    ENDED = "ended"


def end_turn_for_waiting_first_run(
    index_attempt_id: int,
    db_session: Session,
    *,
    min_wait: timedelta,
    max_unprocessed_batches: int,
    batches_stored: int,
    reason: str,
) -> TurnState:
    """Marks a running first index INTERRUPTED when a connector that never fetched
    waits for a slot.

    The waiting attempt must be newer than this one and the first of its connector
    that fetches. So it ends the turn of each other run at most once, also when its
    task is lost, and two long runs do not take turns forever. The run must be one
    that ``should_index`` starts again at once, and it must have indexed a document,
    because ``get_latest_valid_checkpoint`` drops the checkpoint after many runs
    without one.

    A batch that is not processed yet keeps the run alive: the next attempt would send
    it again while a worker still has it. The caller stops fetching and asks again."""
    attempt = db_session.execute(
        select(IndexAttempt)
        .where(IndexAttempt.id == index_attempt_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one()
    cc_pair = attempt.connector_credential_pair
    unprocessed_batches = batches_stored - (attempt.completed_batches or 0)
    earlier = aliased(IndexAttempt)
    may_end = (
        not attempt.status.is_terminal()
        and not attempt.cancellation_requested
        and not attempt.from_beginning
        and not attempt.is_backfill
        and ((attempt.total_docs_indexed or 0) > 0 or unprocessed_batches > 0)
        and unprocessed_batches <= max_unprocessed_batches
        and cc_pair.status == ConnectorCredentialPairStatus.INITIAL_INDEXING
        and cc_pair.connector.refresh_freq is not None
        and cc_pair.connector.input_type != InputType.EVENT
        # During a model change the current index may take no new run.
        and get_secondary_search_settings(db_session) is None
    )
    if may_end and db_session.scalar(
        select(
            exists().where(
                IndexAttempt.id > index_attempt_id,
                IndexAttempt.status == IndexingStatus.NOT_STARTED,
                IndexAttempt.celery_task_id.is_not(None),
                # A paused or canceled attempt stays NOT_STARTED until the next check.
                IndexAttempt.cancellation_requested.is_(False),
                IndexAttempt.connector_credential_pair.has(
                    ConnectorCredentialPair.status.in_(
                        ConnectorCredentialPairStatus.active_statuses()
                    )
                ),
                IndexAttempt.targeted_reindex_job_id.is_(None),
                IndexAttempt.is_backfill.is_(False),
                IndexAttempt.time_created < func.now() - min_wait,
                ~exists().where(
                    earlier.connector_credential_pair_id
                    == IndexAttempt.connector_credential_pair_id,
                    earlier.poll_range_end.is_not(None),
                ),
            )
        )
    ):
        if unprocessed_batches <= 0:
            mark_attempt_interrupted(index_attempt_id, db_session, reason)
            return TurnState.ENDED
        state = TurnState.WAITS_FOR_BATCHES
    else:
        state = TurnState.KEEPS_SLOT
    db_session.rollback()
    return state
