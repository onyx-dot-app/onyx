from collections.abc import Sequence
from datetime import datetime

from sqlalchemy.orm import Session

from onyx.configs.app_configs import DISABLE_INDEX_UPDATE_ON_SWAP
from onyx.configs.constants import DocumentSource
from onyx.connectors.models import InputType
from onyx.db.cc_pair_run_resolution import get_resolution_times
from onyx.db.connector_edit_requests import get_reindex_request_backoff
from onyx.db.connector_event_inbox import event_pair_has_work
from onyx.db.engine.time_utils import get_db_current_time
from onyx.db.enums import (
    CCPairRunKind,
    ConnectorCredentialPairStatus,
    IndexingStatus,
    IndexModelStatus,
)
from onyx.db.index_attempt import get_recent_attempts_for_cc_pair
from onyx.db.models import (
    Connector,
    ConnectorCredentialPair,
    IndexAttempt,
    SearchSettings,
)
from onyx.indexing.indexing_heartbeat import IndexingHeartbeatInterface
from onyx.redis.redis_connector import RedisConnector
from onyx.utils.logger import setup_logger

logger = setup_logger()

NUM_REPEAT_ERRORS_BEFORE_REPEATED_ERROR_STATE = 5
# How long an event pair waits after a failed attempt before the next run.
EVENT_PAIR_RETRY_AFTER_FAILURES_SECONDS = 300


# NOTE: we're in the process of removing all fences from indexing; this will
# eventually no longer be used. For now, it is used only for connector pausing.
class IndexingCallback(IndexingHeartbeatInterface):
    def __init__(
        self,
        redis_connector: RedisConnector,
    ):
        self.redis_connector = redis_connector

    def should_stop(self) -> bool:
        return bool(self.redis_connector.stop.fenced)

    def progress(self, tag: str, amount: int) -> None:
        pass


def failures_before_repeated_error_state(connector: Connector) -> int:
    """How many failed attempts in a row flag a pair. A connector without a
    refresh_freq does not retry on its own, so one failure is enough."""
    if connector.refresh_freq is None:
        return 1
    return NUM_REPEAT_ERRORS_BEFORE_REPEATED_ERROR_STATE


def repeated_error_alert(
    connector_name: str, source: str, failures_needed: int
) -> tuple[str, str]:
    """The flagged connector alert's title and description."""
    if failures_needed == 1:
        return (
            f"Connector '{connector_name}' has failed",
            f"The {source} connector failed and has been flagged. "
            "Check its indexing history and credentials.",
        )
    return (
        f"Connector '{connector_name}' has entered repeated error state",
        f"The {source} connector has failed repeatedly and has been flagged. "
        "Check its indexing history and credentials.",
    )


def _recent_attempts(
    cc_pair: ConnectorCredentialPair,
    search_settings_id: int,
    db_session: Session,
    loaded: Sequence[IndexAttempt] | None,
) -> Sequence[IndexAttempt]:
    if loaded is not None:
        return loaded
    return get_recent_attempts_for_cc_pair(
        cc_pair_id=cc_pair.id,
        search_settings_id=search_settings_id,
        limit=NUM_REPEAT_ERRORS_BEFORE_REPEATED_ERROR_STATE,
        db_session=db_session,
    )


def _failed_streak(
    connector: Connector, recent_attempts: Sequence[IndexAttempt]
) -> Sequence[IndexAttempt]:
    """The latest of the attempts when enough of them in a row failed to flag
    the pair, else none."""
    failures_needed = failures_before_repeated_error_state(connector)
    most_recent_index_attempts = recent_attempts[:failures_needed]
    if len(most_recent_index_attempts) < failures_needed or any(
        attempt.status != IndexingStatus.FAILED
        for attempt in most_recent_index_attempts
    ):
        return []
    return most_recent_index_attempts


def is_in_repeated_error_state(
    cc_pair: ConnectorCredentialPair,
    search_settings_id: int,
    db_session: Session,
    recent_attempts: Sequence[IndexAttempt] | None = None,
) -> bool:
    """Whether the beat flags the pair: its failed streak holds no failure an
    admin resolved, so resolving the latest one keeps the flag down. A caller
    that checks many pairs passes the attempts it loaded in bulk."""
    streak = _failed_streak(
        cc_pair.connector,
        _recent_attempts(cc_pair, search_settings_id, db_session, recent_attempts),
    )
    if not streak:
        return False
    resolved = get_resolution_times(
        db_session, [(CCPairRunKind.INDEXING, attempt.id) for attempt in streak]
    )
    return not resolved


def _is_reindex_request_due(
    cc_pair_id: int, search_settings_id: int, db_session: Session
) -> bool:
    """A pending re-index request is due at once. After failed attempts it
    waits for a capped exponential backoff, and then retries."""
    backoff = get_reindex_request_backoff(db_session, cc_pair_id, search_settings_id)
    if backoff is None:
        return True
    if get_db_current_time(db_session) < backoff.retry_after:
        return False
    logger.warning(
        "Retrying a full re-index request after failed attempts: "
        "cc_pair=%s failure_count=%s",
        cc_pair_id,
        backoff.failure_count,
    )
    return True


def _event_pair_is_due(
    cc_pair: ConnectorCredentialPair,
    last_index_attempt: IndexAttempt,
    db_session: Session,
    now: datetime | None,
) -> bool:
    """An event pair runs when its inbox has work, not on a poll interval.
    After a failed attempt it waits a fixed backoff before the next run."""
    if not event_pair_has_work(db_session, cc_pair.id):
        return False
    if last_index_attempt.status != IndexingStatus.FAILED:
        return True
    since_last = (
        now or get_db_current_time(db_session)
    ) - last_index_attempt.time_updated
    return since_last.total_seconds() >= EVENT_PAIR_RETRY_AFTER_FAILURES_SECONDS


def should_index(
    cc_pair: ConnectorCredentialPair,
    search_settings_instance: SearchSettings,
    secondary_index_building: bool,
    db_session: Session,
    recent_attempts: Sequence[IndexAttempt] | None = None,
    now: datetime | None = None,
) -> bool:
    """Checks various global settings and past indexing attempts to determine if
    we should try to start indexing the cc pair / search setting combination.

    Note that tactical checks such as preventing overlap with a currently running task
    are not handled here.

    A caller that checks many pairs passes the attempts and the database time
    that it loaded in bulk.

    Return True if we should try to index, False if not.
    """
    connector = cc_pair.connector
    recent_attempts = _recent_attempts(
        cc_pair, search_settings_instance.id, db_session, recent_attempts
    )
    last_index_attempt = recent_attempts[0] if recent_attempts else None
    # Retries back off on the raw failed streak, so a resolve does not speed them up.
    all_recent_errored = bool(_failed_streak(connector, recent_attempts))

    # don't kick off indexing for `NOT_APPLICABLE` sources
    if connector.source == DocumentSource.NOT_APPLICABLE:
        return False

    # User Library files are stored directly; there is no connector to fetch with.
    if connector.source == DocumentSource.CRAFT_FILE:
        return False

    if DISABLE_INDEX_UPDATE_ON_SWAP:
        if (
            search_settings_instance.status == IndexModelStatus.PRESENT
            and secondary_index_building
        ):
            return False

    # Legacy FUTURE reindex indexes once, then stops so the swap can fire. A
    # port-flow FUTURE polls continuously like PRESENT (its synthetic seed primes
    # the cursor), so skip this block and fall through.
    # TODO(subash): drop this branch once all FUTUREs use the port flow.
    if (
        search_settings_instance.status == IndexModelStatus.FUTURE
        and not search_settings_instance.use_port_flow
    ):
        if last_index_attempt:
            # No new index if the last index attempt succeeded
            # Once is enough. The model will never be able to swap otherwise.
            if last_index_attempt.status == IndexingStatus.SUCCESS:
                return False

            if last_index_attempt.status == IndexingStatus.NOT_STARTED:
                return False

            if last_index_attempt.status == IndexingStatus.IN_PROGRESS:
                return False
        else:
            if connector.id == 0 or connector.source == DocumentSource.INGESTION_API:
                return False
        return True

    # If the connector is paused or is the ingestion API, don't index
    # NOTE: during an embedding model switch over, the following logic
    # is bypassed by the above check for a future model
    if (
        not cc_pair.status.is_active()
        or connector.id == 0
        or connector.source == DocumentSource.INGESTION_API
    ):
        return False

    if search_settings_instance.status.is_current():
        if cc_pair.indexing_trigger is not None:
            return True
        # The first attempt spends the trigger. A pending prune-after-reindex
        # or full re-index request keeps the pair due until a full re-index
        # succeeds, even without refresh_freq, with a backoff after failed
        # attempts.
        if (
            cc_pair.prune_after_reindex_requested_at is not None
            or cc_pair.full_reindex_requested_at is not None
        ):
            return _is_reindex_request_due(
                cc_pair.id, search_settings_instance.id, db_session
            )

    # if no attempt has ever occurred, we should index regardless of refresh_freq
    if not last_index_attempt:
        return True

    if connector.input_type == InputType.EVENT:
        return _event_pair_is_due(cc_pair, last_index_attempt, db_session, now)

    if connector.refresh_freq is None:
        return False

    # if in the "initial" phase, we should always try and kick-off indexing
    # as soon as possible if there is no ongoing attempt. In other words,
    # no delay UNLESS we're repeatedly failing to index.
    if (
        cc_pair.status == ConnectorCredentialPairStatus.INITIAL_INDEXING
        and not all_recent_errored
    ):
        return True

    current_db_time = now or get_db_current_time(db_session)
    time_since_index = current_db_time - last_index_attempt.time_updated
    if time_since_index.total_seconds() < connector.refresh_freq:
        return False

    return True
