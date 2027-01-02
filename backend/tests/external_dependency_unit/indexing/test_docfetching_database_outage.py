"""An attempt whose process ended while the database was away ends as FAILED when the
database is back. If nobody fails it, its connector does not sync until the heartbeat
limit. Only the connection is simulated: each session call raises what a refused
connection raises."""

from collections.abc import Callable, Generator
from contextlib import AbstractContextManager
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from celery.worker import state as worker_state
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.docfetching import tasks as docfetching_tasks
from onyx.background.celery.tasks.docfetching.tasks import docfetching_proxy_task
from onyx.background.indexing import run_docfetching
from onyx.background.indexing.run_docfetching import mark_attempt_failed_unless_terminal
from onyx.configs.constants import DocumentSource
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import IndexingStatus
from onyx.db.models import ConnectorCredentialPair, IndexAttempt
from onyx.db.search_settings import get_current_search_settings
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
)

_FAILED_CONNECTIONS = 3


class _Database:
    """Refuses the next ``refuse`` sessions, then works again."""

    def __init__(self) -> None:
        self.refuse = 0
        self.refused = 0
        self.on_refuse: Callable[[], None] | None = None

    def go_away(self) -> None:
        self.refuse = _FAILED_CONNECTIONS

    def session(self) -> AbstractContextManager[Session]:
        if self.refuse:
            self.refuse -= 1
            self.refused += 1
            if self.on_refuse:
                self.on_refuse()
            raise OperationalError("connect", {}, Exception("connection refused"))
        return get_session_with_current_tenant()


@pytest.fixture
def database(monkeypatch: pytest.MonkeyPatch) -> _Database:
    database = _Database()
    for module in (docfetching_tasks, run_docfetching):
        monkeypatch.setattr(module, "get_session_with_current_tenant", database.session)
    monkeypatch.setattr(docfetching_tasks, "sleep", lambda _seconds: None)
    monkeypatch.setattr(run_docfetching, "_DATABASE_RETRY_SECONDS", 0)
    return database


@pytest.fixture
def cc_pair(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[ConnectorCredentialPair, None, None]:
    pair = make_cc_pair(db_session, DocumentSource.WEB)
    try:
        yield pair
    finally:
        db_session.rollback()
        db_session.query(IndexAttempt).filter(
            IndexAttempt.connector_credential_pair_id == pair.id
        ).delete(synchronize_session="fetch")
        db_session.commit()
        cleanup_cc_pair(db_session, pair)


def _add_attempt(
    db_session: Session, cc_pair: ConnectorCredentialPair, status: IndexingStatus
) -> IndexAttempt:
    attempt = IndexAttempt(
        connector_credential_pair_id=cc_pair.id,
        search_settings_id=get_current_search_settings(db_session).id,
        from_beginning=False,
        status=status,
        celery_task_id=f"test_celery_task_{uuid4().hex[:8]}",
    )
    db_session.add(attempt)
    db_session.commit()
    return attempt


def _reload(db_session: Session, attempt: IndexAttempt) -> IndexAttempt:
    db_session.expire_all()
    db_session.refresh(attempt)
    return attempt


def _run_watchdog(
    attempt: IndexAttempt,
    job: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    on_submit: Callable[[], None] = lambda: None,
) -> None:
    client = MagicMock()

    def submit(*_args: object) -> MagicMock:
        on_submit()
        return job

    client.submit.side_effect = submit
    monkeypatch.setattr(docfetching_tasks, "SimpleJobClient", lambda: client)
    docfetching_proxy_task.run(
        index_attempt_id=attempt.id,  # ty: ignore[invalid-argument-type]
        cc_pair_id=attempt.connector_credential_pair_id,  # ty: ignore[invalid-argument-type]
        search_settings_id=attempt.search_settings_id,  # ty: ignore[invalid-argument-type]
        tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,  # ty: ignore[invalid-argument-type]
    )


def _failed_job() -> MagicMock:
    job = MagicMock(status="error")
    job.process.exitcode = 255
    job.exception.return_value = "the traceback of the process"
    return job


def test_the_process_waits_for_the_database_to_record_its_error(
    db_session: Session, cc_pair: ConnectorCredentialPair, database: _Database
) -> None:
    attempt = _add_attempt(db_session, cc_pair, IndexingStatus.IN_PROGRESS)

    database.go_away()
    mark_attempt_failed_unless_terminal(attempt.id, RuntimeError("the real error"))

    assert database.refused == _FAILED_CONNECTIONS
    failed = _reload(db_session, attempt)
    assert failed.status == IndexingStatus.FAILED
    assert failed.error_msg == "the real error"


def test_a_status_set_during_the_wait_is_kept(
    db_session: Session, cc_pair: ConnectorCredentialPair, database: _Database
) -> None:
    attempt = _add_attempt(db_session, cc_pair, IndexingStatus.IN_PROGRESS)

    def finish_elsewhere() -> None:
        attempt.status = IndexingStatus.SUCCESS
        db_session.commit()

    database.on_refuse = finish_elsewhere
    database.go_away()
    mark_attempt_failed_unless_terminal(attempt.id, RuntimeError("late failure"))

    kept = _reload(db_session, attempt)
    assert kept.status == IndexingStatus.SUCCESS
    assert kept.error_msg is None


def test_a_worker_shutdown_ends_the_wait(
    db_session: Session,
    cc_pair: ConnectorCredentialPair,
    database: _Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempt = _add_attempt(db_session, cc_pair, IndexingStatus.IN_PROGRESS)
    # What Celery sets on SIGTERM.
    monkeypatch.setattr(worker_state, "should_stop", 0)

    database.go_away()
    mark_attempt_failed_unless_terminal(attempt.id, RuntimeError("the real error"))

    assert database.refused == 1


def test_the_watchdog_waits_for_the_database_to_read_the_result(
    db_session: Session,
    cc_pair: ConnectorCredentialPair,
    database: _Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The process could not record its error, for example because it was killed."""
    attempt = _add_attempt(db_session, cc_pair, IndexingStatus.NOT_STARTED)
    job = _failed_job()

    def done() -> bool:
        if not database.refused:
            database.go_away()
        return True

    job.done.side_effect = done

    with pytest.raises(RuntimeError, match="the traceback of the process"):
        _run_watchdog(attempt, job, monkeypatch)

    assert database.refused == _FAILED_CONNECTIONS
    failed = _reload(db_session, attempt)
    assert failed.status == IndexingStatus.FAILED
    assert failed.full_exception_trace is not None
    assert "the traceback of the process" in failed.full_exception_trace


def test_the_watchdog_fails_an_attempt_that_started_without_the_database(
    db_session: Session,
    cc_pair: ConnectorCredentialPair,
    database: _Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No heartbeat limit covers an attempt that is still NOT_STARTED."""
    attempt = _add_attempt(db_session, cc_pair, IndexingStatus.NOT_STARTED)
    job = _failed_job()

    with pytest.raises(RuntimeError, match="connection refused"):
        _run_watchdog(attempt, job, monkeypatch, on_submit=database.go_away)

    job.terminate_and_wait.assert_called_once()
    assert _reload(db_session, attempt).status == IndexingStatus.FAILED


def test_a_second_delivery_in_an_outage_keeps_the_running_attempt(
    db_session: Session,
    cc_pair: ConnectorCredentialPair,
    database: _Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempt = _add_attempt(db_session, cc_pair, IndexingStatus.IN_PROGRESS)
    submitted = MagicMock()
    database.go_away()

    _run_watchdog(attempt, _failed_job(), monkeypatch, on_submit=submitted)

    submitted.assert_not_called()
    assert database.refused == _FAILED_CONNECTIONS
    kept = _reload(db_session, attempt)
    assert kept.status == IndexingStatus.IN_PROGRESS
    assert kept.error_msg is None
