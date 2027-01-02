"""End scheduled runs whose chat response is in flight: a run that waits for
approval when a fire replaces it, when its wait expires or when its task
pauses or is deleted, and each in-flight run of a deleted task."""

from uuid import UUID

from sqlalchemy.orm import Session

from onyx.agents.models import RunFailure, RunFailureKind
from onyx.cache.factory import get_cache_backend
from onyx.chat.run_store import cancel_parked_response, stop_response
from onyx.db.enums import ScheduledTaskErrorClass, ScheduledTaskRunStatus
from onyx.db.models import ScheduledTaskRun
from onyx.db.scheduled_task import (
    get_run_response,
    list_chat_runs_in_flight,
    list_parked_runs_of_stopped_tasks,
    mark_run_status,
    sync_chat_run__no_commit,
)
from onyx.utils.logger import setup_logger

logger = setup_logger()

TASK_PAUSED_FAILURE = RunFailure(
    kind=RunFailureKind.STOPPED_BY_USER, message="The automation was paused."
)
TASK_DELETED_FAILURE = RunFailure(
    kind=RunFailureKind.STOPPED_BY_USER, message="The automation was deleted."
)


def cancel_parked_runs__no_commit(
    db_session: Session,
    tenant_id: str,
    runs: list[ScheduledTaskRun],
    error_class: ScheduledTaskErrorClass,
    failure: RunFailure,
) -> None:
    """Cancel runs that wait for approval. An answer can resume a response
    before its run status follows; such a run is synced instead, so it
    counts as in flight. `failure` is the reason that the response keeps."""
    cache = get_cache_backend()
    for run in runs:
        response = (
            get_run_response(db_session, run.chat_session_id)
            if run.chat_session_id is not None
            else None
        )
        if response is not None and cancel_parked_response(
            cache, tenant_id, response.id, failure
        ):
            mark_run_status(
                db_session=db_session,
                run_id=run.id,
                status=ScheduledTaskRunStatus.CANCELLED,
                error_class=error_class,
            )
        else:
            if response is not None:
                db_session.refresh(response)
            sync_chat_run__no_commit(db_session, run)


def stop_runs_of_deleted_task__no_commit(
    db_session: Session, tenant_id: str, task_id: UUID
) -> None:
    """Stop each in-flight run of a deleted task, also the work that an
    approval resumed. A parked response ends now and its run is CANCELLED;
    a running response stops, and its executor records the end. A run whose
    response does not exist yet runs to its end. A response that parks while
    this runs keeps the Stop request, and the hourly sweep ends it
    (`cancel_parked_runs_of_stopped_tasks__no_commit`). A Stop that fails is
    logged and does not stop the delete; the sweep ends the run if it parks."""
    cache = get_cache_backend()
    for run in list_chat_runs_in_flight(db_session=db_session, task_id=task_id):
        if run.chat_session_id is None:
            continue
        try:
            with db_session.begin_nested():
                response = get_run_response(db_session, run.chat_session_id)
                if response is None:
                    continue
                stop_response(cache, tenant_id, response.id, reason="user")
                db_session.refresh(response)
                sync_chat_run__no_commit(db_session, run)
        except Exception:
            logger.exception("Could not stop run %s of a deleted task", run.id)


def cancel_parked_runs_of_stopped_tasks__no_commit(
    db_session: Session, tenant_id: str
) -> list[ScheduledTaskRun]:
    """Cancel the parked runs that a pause or a delete missed: a response
    that parked while the delete stopped it, or after the pause read its run.
    Returns the runs that it checked."""
    deleted = list_parked_runs_of_stopped_tasks(db_session, deleted=True)
    cancel_parked_runs__no_commit(
        db_session,
        tenant_id,
        deleted,
        ScheduledTaskErrorClass.USER_CANCELLED,
        TASK_DELETED_FAILURE,
    )
    paused = list_parked_runs_of_stopped_tasks(db_session, deleted=False)
    cancel_parked_runs__no_commit(
        db_session,
        tenant_id,
        paused,
        ScheduledTaskErrorClass.USER_CANCELLED,
        TASK_PAUSED_FAILURE,
    )
    return deleted + paused
