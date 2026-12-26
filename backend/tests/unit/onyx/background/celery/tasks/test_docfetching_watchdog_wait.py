"""The watchdog waits on the docfetching process, not on a fixed sleep, so a short
attempt gives its slot back when the process ends."""

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from unittest.mock import MagicMock

import pytest

from onyx.background.celery.tasks.docfetching import tasks, worker_shutdown


@contextmanager
def _session() -> Iterator[MagicMock]:
    yield MagicMock()


@pytest.fixture
def job(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    job = MagicMock()
    job.lost_fork_server.return_value = False
    client = MagicMock()
    client.submit.return_value = job
    monkeypatch.setattr(tasks, "SimpleJobClient", lambda: client)
    monkeypatch.setattr(tasks, "get_session_with_current_tenant", _session)
    attempt = MagicMock(status=tasks.IndexingStatus.NOT_STARTED, total_batches=None)
    monkeypatch.setattr(tasks, "get_index_attempt", lambda *_, **__: attempt)
    monkeypatch.setattr(tasks, "on_index_attempt_status_change", MagicMock())
    monkeypatch.setattr(worker_shutdown, "_worker_shutting_down", threading.Event())
    return job


def _run_watchdog() -> None:
    tasks.docfetching_proxy_task.run(
        index_attempt_id=10,  # ty: ignore[invalid-argument-type]
        cc_pair_id=1,  # ty: ignore[invalid-argument-type]
        search_settings_id=1,  # ty: ignore[invalid-argument-type]
        tenant_id="public",  # ty: ignore[invalid-argument-type]
    )


def test_the_watchdog_waits_on_the_process(job: MagicMock) -> None:
    job.status = "finished"
    job.done.return_value = True

    _run_watchdog()

    job.wait.assert_called_once_with(timeout=tasks.WATCHDOG_POLL_SECONDS)


def test_a_deploy_that_stops_the_process_first_interrupts_the_attempt(
    job: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """supervisord sends SIGTERM to the whole process group. The process can end before
    the worker's own handler sets the shutdown flag."""
    job.status = "error"
    job.done.return_value = True
    job.process.exitcode = 143

    def _handler_runs_during_the_wait(_timeout: float) -> bool:
        worker_shutdown.signal_worker_shutting_down()
        return True

    monkeypatch.setattr(
        tasks, "wait_for_worker_shutdown", _handler_runs_during_the_wait
    )
    interrupted = MagicMock()
    failed = MagicMock()
    monkeypatch.setattr(tasks, "mark_attempt_interrupted", interrupted)
    monkeypatch.setattr(tasks, "mark_attempt_failed", failed)

    _run_watchdog()

    interrupted.assert_called_once()
    failed.assert_not_called()


def test_a_lost_fork_server_interrupts_the_attempt(
    job: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One failed attempt can flag a connector, and here the connector did not fail."""
    job.status = "error"
    job.done.return_value = True
    job.process.exitcode = 255
    job.lost_fork_server.return_value = True
    monkeypatch.setattr(tasks, "SHUTDOWN_SIGNAL_GRACE_SECONDS", 0.0)
    interrupted = MagicMock()
    failed = MagicMock()
    monkeypatch.setattr(tasks, "mark_attempt_interrupted", interrupted)
    monkeypatch.setattr(tasks, "mark_attempt_failed", failed)

    _run_watchdog()

    interrupted.assert_called_once()
    failed.assert_not_called()
