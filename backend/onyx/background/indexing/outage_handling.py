"""When a service outage fails an index attempt instead of single documents."""

import traceback

from sqlalchemy.orm import Session

from onyx.background.celery.tasks.docprocessing.utils import (
    NUM_REPEAT_ERRORS_BEFORE_REPEATED_ERROR_STATE,
    failed_in_service_outage,
)
from onyx.connectors.models import ConnectorFailure
from onyx.db.constants import SERVICE_OUTAGE_ERROR_MESSAGE_PREFIX
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.index_attempt import (
    get_index_attempt,
    get_recent_completed_attempts_for_cc_pair,
    mark_attempt_failed,
)
from onyx.db.models import IndexAttempt
from onyx.indexing.indexing_pipeline import DocumentPushFailure
from onyx.indexing.service_outage import ServiceOutage, get_service_outage
from onyx.utils.logger import setup_logger

logger = setup_logger()


def _next_run_repeats_failed_batch(attempt: IndexAttempt) -> bool:
    """Whether another run starts by itself after ``attempt`` fails and reads the same
    window. A full run and a backfill resume nothing, and without a refresh_freq the
    pair does not run again."""
    if attempt.is_backfill or attempt.from_beginning:
        return False
    search_settings = attempt.search_settings
    if (
        search_settings is not None
        and search_settings.status.is_future()
        and not search_settings.use_port_flow
    ):
        # should_index repeats these until one succeeds.
        return True
    return attempt.connector_credential_pair.connector.refresh_freq is not None


def _outage_limit_reached(db_session: Session, attempt: IndexAttempt) -> bool:
    """Whether an outage failed enough runs in a row to flag the pair."""
    earlier_attempts = [
        earlier
        for earlier in get_recent_completed_attempts_for_cc_pair(
            cc_pair_id=attempt.connector_credential_pair_id,
            search_settings_id=attempt.search_settings_id,
            # Another batch can have failed this attempt already.
            limit=NUM_REPEAT_ERRORS_BEFORE_REPEATED_ERROR_STATE + 1,
            db_session=db_session,
        )
        if earlier.id != attempt.id
    ][:NUM_REPEAT_ERRORS_BEFORE_REPEATED_ERROR_STATE]
    return len(
        earlier_attempts
    ) == NUM_REPEAT_ERRORS_BEFORE_REPEATED_ERROR_STATE and all(
        map(failed_in_service_outage, earlier_attempts)
    )


def _get_outage_that_fails_attempt(
    db_session: Session, index_attempt_id: int, failures: list[ConnectorFailure]
) -> Exception | None:
    """The service outage for which the attempt must fail, or None when the batch counts
    with its failed documents.

    A counted batch moves the cursor past its documents. In an outage that loses good
    documents, so the attempt fails and the next one sends the batch again. One document
    can keep a service busy each time it is sent, so after enough failed runs in a row
    such a failure counts as the document's own."""
    errors_by_outage: dict[ServiceOutage, Exception] = {}
    for failure in failures:
        # A document whose push failed is in the index. A later run skips it as
        # unchanged, so its failure must be recorded now.
        if failure.exception is None or isinstance(
            failure.exception, DocumentPushFailure
        ):
            continue
        if outage := get_service_outage(failure.exception):
            errors_by_outage.setdefault(outage, failure.exception)
    if not errors_by_outage:
        return None

    attempt = get_index_attempt(
        db_session,
        index_attempt_id,
        eager_load_cc_pair=True,
        eager_load_search_settings=True,
    )
    if attempt is None or not _next_run_repeats_failed_batch(attempt):
        return None
    unreachable = errors_by_outage.get(ServiceOutage.UNREACHABLE)
    if unreachable is not None:
        return unreachable
    if _outage_limit_reached(db_session, attempt):
        return None
    return errors_by_outage[ServiceOutage.BUSY]


def fail_attempt_on_outage(
    index_attempt_id: int, batch_num: int, failures: list[ConnectorFailure]
) -> bool:
    """Fails the attempt when a service outage failed the batch's documents. The caller
    must not count or delete the batch then, so the next attempt sends it again."""
    with get_session_with_current_tenant() as db_session:
        outage = _get_outage_that_fails_attempt(db_session, index_attempt_id, failures)
        if outage is None:
            return False
        logger.error(
            "Service outage, failing the attempt: attempt=%s batch_num=%s error=%s",
            index_attempt_id,
            batch_num,
            outage,
        )
        mark_attempt_failed(
            index_attempt_id,
            db_session,
            failure_reason=f"{SERVICE_OUTAGE_ERROR_MESSAGE_PREFIX} {outage}",
            full_exception_trace="".join(traceback.format_exception(outage)),
            # A stop, a cancel or another batch can have ended it first.
            unless_terminal=True,
        )
    return True
