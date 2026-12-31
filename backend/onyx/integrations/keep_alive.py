"""Some services end a sign-in that nobody renews for some days (Okta 7 by
default, Linear 30, Atlassian 90). A chat turn does not renew the tokens of
its apps, so an app that no call uses gets its renewal here, beside the turn."""

import threading
from collections.abc import Collection
from datetime import datetime, timedelta, timezone

from onyx.agents.concurrency import WorkTracker
from onyx.cache.factory import get_cache_backend
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import IntegrationConnectionStatus
from onyx.db.integration import get_integration_by_id
from onyx.db.integration_connection import get_connection_by_id
from onyx.db.models import IntegrationConnection
from onyx.integrations.connection_models import read_connection
from onyx.integrations.connections import renew_connection
from onyx.utils.logger import setup_logger
from onyx.utils.threadpool_concurrency import start_thread_with_context

logger = setup_logger()

# Well below the shortest limit of a service.
IDLE_BEFORE_RENEWAL = timedelta(days=1)
_ATTEMPT_INTERVAL_S = 24 * 60 * 60
_ATTEMPT_KEY_PREFIX = "integration_keep_alive:"
# A sign-in server that does not answer keeps at most this many threads of the
# process. A turn that finds no free one leaves the renewal to a later turn.
MAX_RENEWAL_THREADS = 4
# One token request (30 s) and the tries to save its answer (10 s) end within
# this time.
_SHUTDOWN_WAIT_S = 45.0
_free_threads = threading.BoundedSemaphore(MAX_RENEWAL_THREADS)
renewal_work = WorkTracker()
_stopping = threading.Event()


def is_idle(connection: IntegrationConnection) -> bool:
    """Whether the sign-in can be renewed, and its access token expired more
    than ``IDLE_BEFORE_RENEWAL`` ago."""
    record = read_connection(connection)
    return (
        record.status is IntegrationConnectionStatus.CONNECTED
        and bool(record.secret.refresh_token)
        and record.expires_at is not None
        and record.expires_at <= datetime.now(timezone.utc) - IDLE_BEFORE_RENEWAL
    )


def renew_idle_in_background(connections: Collection[IntegrationConnection]) -> None:
    """Renew the connections in one thread, each at most once a day."""
    if not connections or not _free_threads.acquire(blocking=False):
        return
    idle = [(connection.id, connection.integration_id) for connection in connections]
    renewal_work.started()
    try:
        start_thread_with_context(
            _renew_idle, name="integration-keep-alive", args=(idle,)
        )
    except Exception:
        _free_threads.release()
        renewal_work.finished()
        logger.exception("Could not start the renewal of the idle sign-ins")


def _renew_idle(idle: Collection[tuple[int, int]]) -> None:
    try:
        for connection_id, integration_id in idle:
            if _stopping.is_set() or not threading.main_thread().is_alive():
                return
            if get_cache_backend().set_if_absent(
                f"{_ATTEMPT_KEY_PREFIX}{connection_id}", 1, ex=_ATTEMPT_INTERVAL_S
            ):
                _renew(connection_id, integration_id)
    except Exception:
        logger.exception("Could not renew the idle sign-ins")
    finally:
        _free_threads.release()
        renewal_work.finished()


def _renew(connection_id: int, integration_id: int) -> None:
    with get_session_with_current_tenant() as db_session:
        integration = get_integration_by_id(integration_id, db_session)
        connection = get_connection_by_id(db_session, connection_id)
        if integration is None or connection is None:
            return
        user_id = connection.user_id
    renew_connection(connection_id, user_id, integration)


def finish_renewals() -> None:
    """Wait for the renewal of each thread before the API server stops: the service can have
    ended the old refresh token. uvicorn ends the process with a signal, so the
    exit does not wait for the threads. The exit of a worker does: they are not
    daemons."""
    _stopping.set()
    try:
        if not renewal_work.wait_idle(_SHUTDOWN_WAIT_S):
            logger.warning("Sign-in renewals did not end before the shutdown")
    finally:
        _stopping.clear()
