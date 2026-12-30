"""A run whose source gives nothing for a very long time fails, which frees the
docfetching thread. A slow source that still works keeps its run."""

import threading
from collections.abc import Callable, Generator, Iterator
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.docfetching import tasks as docfetching_tasks
from onyx.background.indexing import source_wait
from onyx.background.indexing.run_docfetching import _timed_connector_runs
from onyx.configs.constants import (
    DOCFETCHING_SOURCE_WAIT_LIMIT_SECONDS,
    DocumentSource,
)
from onyx.db.enums import IndexingStatus
from onyx.db.models import ConnectorCredentialPair, IndexAttempt
from onyx.db.search_settings import get_current_search_settings
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
)

_JUST_BELOW_THE_LIMIT = DOCFETCHING_SOURCE_WAIT_LIMIT_SECONDS - 60


@pytest.fixture
def cc_pair(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[ConnectorCredentialPair, None, None]:
    pair = make_cc_pair(db_session, DocumentSource.IMAP)
    try:
        yield pair
    finally:
        db_session.rollback()
        db_session.query(IndexAttempt).filter(
            IndexAttempt.connector_credential_pair_id == pair.id
        ).delete(synchronize_session="fetch")
        db_session.commit()
        cleanup_cc_pair(db_session, pair)


class _Run:
    """The docfetching task with a clock that the test moves. The heartbeat
    beats once after each move."""

    def __init__(self) -> None:
        self._now = 0.0
        self._beat: Callable[[], None] = lambda: None

    def monotonic(self) -> float:
        return self._now

    def pass_time(self, seconds: float) -> None:
        self._now += seconds
        self._beat()

    def start_heartbeat(
        self, _index_attempt_id: int, on_beat: Callable[[], None] | None = None
    ) -> tuple[threading.Thread, threading.Event]:
        if on_beat is not None:
            self._beat = on_beat
        return MagicMock(), threading.Event()


def _status_after(
    run_connector: Callable[[_Run, int], None],
    db_session: Session,
    cc_pair: ConnectorCredentialPair,
    monkeypatch: pytest.MonkeyPatch,
) -> IndexAttempt:
    attempt = IndexAttempt(
        connector_credential_pair_id=cc_pair.id,
        search_settings_id=get_current_search_settings(db_session).id,
        from_beginning=False,
        status=IndexingStatus.IN_PROGRESS,
        celery_task_id=f"test_celery_task_{uuid4().hex[:8]}",
    )
    db_session.add(attempt)
    db_session.commit()

    run = _Run()
    monkeypatch.setattr(source_wait, "time", run)
    monkeypatch.setattr(source_wait, "_waiting_since", None)
    monkeypatch.setattr(docfetching_tasks, "start_heartbeat", run.start_heartbeat)
    monkeypatch.setattr(
        docfetching_tasks,
        "_docfetching_task",
        lambda *_args: run_connector(run, attempt.id),
    )
    docfetching_tasks.docfetching_task(
        MagicMock(),
        attempt.id,
        cc_pair.id,
        attempt.search_settings_id,
        False,
        POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
    )
    db_session.refresh(attempt)
    return attempt


def _silent_first_listing(run: _Run, attempt_id: int) -> None:
    def connector() -> Iterator[Any]:
        run.pass_time(DOCFETCHING_SOURCE_WAIT_LIMIT_SECONDS)
        yield from ()

    list(_timed_connector_runs(connector(), attempt_id))


def _silent_before_the_first_listing(run: _Run, _attempt_id: int) -> None:
    run.pass_time(DOCFETCHING_SOURCE_WAIT_LIMIT_SECONDS)


def _silent_before_and_in_the_first_listing(run: _Run, attempt_id: int) -> None:
    def connector() -> Iterator[Any]:
        run.pass_time(DOCFETCHING_SOURCE_WAIT_LIMIT_SECONDS / 2)
        yield from ()

    run.pass_time(DOCFETCHING_SOURCE_WAIT_LIMIT_SECONDS / 2)
    list(_timed_connector_runs(connector(), attempt_id))


@pytest.mark.parametrize(
    "run_connector",
    [
        _silent_first_listing,
        _silent_before_the_first_listing,
        _silent_before_and_in_the_first_listing,
    ],
)
def test_a_silent_source_fails_the_run(
    run_connector: Callable[[_Run, int], None],
    db_session: Session,
    cc_pair: ConnectorCredentialPair,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempt = _status_after(run_connector, db_session, cc_pair, monkeypatch)

    assert attempt.status == IndexingStatus.FAILED
    assert attempt.error_msg is not None
    assert attempt.error_msg.startswith("The source gave no data for 36 hours")


def test_a_slow_source_and_slow_processing_keep_the_run(
    db_session: Session,
    cc_pair: ConnectorCredentialPair,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    checkpoint_only = (None, None, None, object())

    def slow_run(run: _Run, attempt_id: int) -> None:
        def connector() -> Iterator[Any]:
            for _ in range(2):
                run.pass_time(_JUST_BELOW_THE_LIMIT)
                yield checkpoint_only

        for _item in _timed_connector_runs(connector(), attempt_id):
            # The listing waits for the workers that process its documents.
            run.pass_time(DOCFETCHING_SOURCE_WAIT_LIMIT_SECONDS)

    attempt = _status_after(slow_run, db_session, cc_pair, monkeypatch)

    assert attempt.status == IndexingStatus.IN_PROGRESS
