"""A copied user starts the next user: the chain of user-file port units.

`check_for_port` starts at most the cap of units for each tick. These tests check that a
finished unit starts the next one, that the cap holds against a tick at the same time,
and that every other end leaves the work to the tick. PortCopier is mocked.
"""

from collections.abc import Generator
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextvars import copy_context
from threading import Barrier
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DataError
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.port import tasks as port_task
from onyx.background.celery.tasks.port.tasks import (
    run_check_for_port,
    run_user_file_port_attempt_task,
)
from onyx.configs.constants import (
    OnyxCeleryPriority,
    OnyxCeleryQueues,
    OnyxCeleryTask,
)
from onyx.db import port_attempt as port_attempt_db
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    IndexModelStatus,
    PortAttemptStatus,
    SwitchoverType,
    UserFileStatus,
)
from onyx.db.models import PortAttempt, SearchSettings, User, UserFile
from onyx.db.port_attempt import (
    PortScope,
    cancel_active_port_attempts,
    create_port_attempt,
    create_port_attempt_below_cap,
    get_port_attempts_for_future,
    mark_port_in_progress,
    mark_port_terminal,
)
from onyx.db.search_settings import get_current_search_settings
from onyx.db.user_file import fetch_port_scope_user_ids
from shared_configs.contextvars import (
    CURRENT_TENANT_ID_CONTEXTVAR,
    get_current_tenant_id,
)
from tests.external_dependency_unit.conftest import create_test_user, delete_test_user
from tests.external_dependency_unit.indexing_helpers import make_future_search_settings

_NUM_USERS = 4


@pytest.fixture
def future_id(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[int, None, None]:
    future = make_future_search_settings(db_session, use_port_flow=True)
    future.use_port_flow = True
    db_session.commit()
    settings_id = future.id
    try:
        # The connector scope is not under test.
        with (
            patch.object(
                port_task,
                "fetch_indexable_standard_connector_credential_pair_ids",
                lambda *_, **__: [],
            ),
            # The tests count units, so they do not follow the environment.
            patch.object(port_task, "MAX_CONCURRENT_USER_FILE_PORT_ATTEMPTS", 1),
            # Other tests can leave tasks in the queues of the broker.
            patch.object(port_task, "celery_get_broker_client"),
            patch.object(port_task, "celery_get_queue_length", return_value=0),
        ):
            yield settings_id
    finally:
        db_session.rollback()
        db_session.query(SearchSettings).filter(
            SearchSettings.id == settings_id
        ).delete(synchronize_session="fetch")
        db_session.commit()


@pytest.fixture
def user_ids(db_session: Session, future_id: int) -> Generator[list[UUID], None, None]:
    """Users with one completed file. Users of other tests count as copied."""
    for other_id in fetch_port_scope_user_ids(db_session):
        attempt = create_port_attempt(
            db_session, None, future_id, port_user_id=other_id
        )
        mark_port_terminal(db_session, attempt.id, PortAttemptStatus.SUCCESS)
    users = [create_test_user(db_session, "portchain") for _ in range(_NUM_USERS)]
    ids = [user.id for user in users]
    for user_id in ids:
        db_session.add(
            UserFile(
                id=uuid4(),
                user_id=user_id,
                file_id=f"portchain_{uuid4().hex[:8]}",
                name="file.txt",
                file_type="text/plain",
                status=UserFileStatus.COMPLETED,
            )
        )
    db_session.commit()
    try:
        yield ids
    finally:
        db_session.rollback()
        db_session.query(UserFile).filter(UserFile.user_id.in_(ids)).delete(
            synchronize_session="fetch"
        )
        for user_id in ids:
            user = db_session.get(User, user_id)
            if user is not None:
                delete_test_user(db_session, user)
        db_session.commit()


def _attempts(
    db_session: Session, future_id: int, user_ids: list[UUID]
) -> list[PortAttempt]:
    """The attempts of the test's users, oldest first."""
    db_session.rollback()
    db_session.expire_all()
    attempts = get_port_attempts_for_future(db_session, future_id)
    return sorted(
        (a for a in attempts if a.port_user_id in user_ids), key=lambda a: a.id
    )


def _run_unit(
    attempt_id: int, celery_app: MagicMock, copy_error: Exception | None = None
) -> None:
    """Run the Celery task body of one unit, as the worker does."""
    copier = MagicMock()
    copier.copy_doc_batch.side_effect = copy_error or (
        lambda ids, **_: (len(ids), False)
    )
    with (
        patch.object(port_task, "PortCopier", return_value=copier),
        patch.object(port_task, "_PORT_BATCH_RETRY_SLEEP_S", 0),
        patch.object(
            run_user_file_port_attempt_task.app, "send_task", celery_app.send_task
        ),
    ):
        run_user_file_port_attempt_task.apply(
            kwargs={
                "port_attempt_id": attempt_id,
                "tenant_id": get_current_tenant_id(),
            },
            throw=True,
        )


def _tick() -> MagicMock:
    celery_app = MagicMock()
    run_check_for_port(get_current_tenant_id(), celery_app)
    return celery_app


def _sent(celery_app: MagicMock) -> list[str]:
    return [call.args[0] for call in celery_app.send_task.call_args_list]


def test_one_tick_copies_every_user_then_asks_for_the_swap(
    db_session: Session, future_id: int, user_ids: list[UUID]
) -> None:
    _tick()
    for done in range(_NUM_USERS):
        attempts = _attempts(db_session, future_id, user_ids)
        assert len(attempts) == done + 1
        celery_app = MagicMock()
        _run_unit(attempts[-1].id, celery_app)
        if done < _NUM_USERS - 1:
            assert _sent(celery_app) == [OnyxCeleryTask.RUN_USER_FILE_PORT_ATTEMPT]
            sent = celery_app.send_task.call_args.kwargs
            assert sent["queue"] == OnyxCeleryQueues.USER_FILE_PORT
            # Not above the live uploads, which use the same worker.
            assert sent["priority"] == OnyxCeleryPriority.HIGH
        else:
            assert _sent(celery_app) == [OnyxCeleryTask.CHECK_FOR_INDEXING]
            sent = celery_app.send_task.call_args.kwargs
            assert sent["kwargs"] == {"tenant_id": get_current_tenant_id()}

    attempts = _attempts(db_session, future_id, user_ids)
    assert {a.port_user_id for a in attempts} == set(user_ids)
    assert {a.status for a in attempts} == {PortAttemptStatus.SUCCESS}


def test_failed_unit_stops_the_chain_and_the_tick_resumes_it(
    db_session: Session, future_id: int, user_ids: list[UUID]
) -> None:
    _tick()
    first = _attempts(db_session, future_id, user_ids)[0]
    celery_app = MagicMock()
    _run_unit(first.id, celery_app, copy_error=RuntimeError("rate limit"))
    celery_app.send_task.assert_not_called()

    _tick()
    attempts = _attempts(db_session, future_id, user_ids)
    assert [a.status for a in attempts] == [
        PortAttemptStatus.FAILED,
        PortAttemptStatus.NOT_STARTED,
    ]
    _run_unit(attempts[-1].id, celery_app)
    assert _sent(celery_app) == [OnyxCeleryTask.RUN_USER_FILE_PORT_ATTEMPT]


def test_chain_leaves_a_failed_user_to_the_tick(
    db_session: Session, future_id: int, user_ids: list[UUID]
) -> None:
    """A user in backoff or paused has an attempt, so the chain does not start it."""
    failed = create_port_attempt(
        db_session, None, future_id, port_user_id=user_ids[0]
    ).id
    mark_port_terminal(db_session, failed, PortAttemptStatus.FAILED, error_msg="x")
    current = create_port_attempt(
        db_session, None, future_id, port_user_id=user_ids[1]
    ).id
    for _ in range(_NUM_USERS - 1):
        celery_app = MagicMock()
        _run_unit(current, celery_app)
        current = _attempts(db_session, future_id, user_ids)[-1].id

    attempts = _attempts(db_session, future_id, user_ids)
    assert len(attempts) == _NUM_USERS
    assert [a.id for a in attempts if a.port_user_id == user_ids[0]] == [failed]


def test_chain_stops_while_uploads_wait_for_the_worker(
    db_session: Session, future_id: int, user_ids: list[UUID]
) -> None:
    """The tick starts the next unit, so a worker that stays full cannot stop the copy."""
    _tick()
    celery_app = MagicMock()
    with patch.object(
        port_task,
        "celery_get_queue_length",
        lambda queue, _: int(queue == OnyxCeleryQueues.USER_FILE_PROCESSING),
    ):
        _run_unit(_attempts(db_session, future_id, user_ids)[0].id, celery_app)
        celery_app.send_task.assert_not_called()
        assert len(_attempts(db_session, future_id, user_ids)) == 1

        tick = _tick()
        assert _sent(tick) == [OnyxCeleryTask.RUN_USER_FILE_PORT_ATTEMPT]
        assert tick.send_task.call_args.kwargs["priority"] == OnyxCeleryPriority.HIGHEST


def test_enqueue_failure_leaves_the_user_to_the_tick(
    db_session: Session, future_id: int, user_ids: list[UUID]
) -> None:
    _tick()
    broken = MagicMock()
    broken.send_task.side_effect = RuntimeError("broker down")
    _run_unit(_attempts(db_session, future_id, user_ids)[0].id, broken)

    attempts = _attempts(db_session, future_id, user_ids)
    assert [a.status for a in attempts] == [
        PortAttemptStatus.SUCCESS,
        PortAttemptStatus.FAILED,
    ]
    assert _sent(_tick()) == [OnyxCeleryTask.RUN_USER_FILE_PORT_ATTEMPT]


def test_superseded_change_does_not_continue(
    db_session: Session, future_id: int, user_ids: list[UUID]
) -> None:
    attempt = create_port_attempt(
        db_session, None, future_id, port_user_id=user_ids[0]
    ).id
    mark_port_in_progress(db_session, attempt)
    mark_port_terminal(db_session, attempt, PortAttemptStatus.SUCCESS)
    future = db_session.get(SearchSettings, future_id)
    assert future is not None
    future.status = IndexModelStatus.PAST
    db_session.commit()

    celery_app = MagicMock()
    _run_unit(attempt, celery_app)

    celery_app.send_task.assert_not_called()
    assert len(_attempts(db_session, future_id, user_ids)) == 1


def test_live_instant_change_continues_without_a_swap_check(
    db_session: Session, future_id: int, user_ids: list[UUID]
) -> None:
    """After an INSTANT swap the target is the PRESENT that still has a source."""
    old_present = get_current_search_settings(db_session)
    future = db_session.get(SearchSettings, future_id)
    assert future is not None
    old_present.status = IndexModelStatus.PAST
    db_session.flush()
    future.switchover_type = SwitchoverType.INSTANT
    future.status = IndexModelStatus.PRESENT
    future.port_backfill_source_id = old_present.id
    db_session.commit()
    sent: list[str] = []
    try:
        current = create_port_attempt(
            db_session, None, future_id, port_user_id=user_ids[0]
        ).id
        for _ in range(_NUM_USERS):
            celery_app = MagicMock()
            _run_unit(current, celery_app)
            sent += _sent(celery_app)
            current = _attempts(db_session, future_id, user_ids)[-1].id
    finally:
        db_session.rollback()
        future.status = IndexModelStatus.PAST
        future.port_backfill_source_id = None
        db_session.flush()
        old_present.status = IndexModelStatus.PRESENT
        db_session.commit()

    assert sent == [OnyxCeleryTask.RUN_USER_FILE_PORT_ATTEMPT] * (_NUM_USERS - 1)


def test_a_cancel_during_the_start_of_a_unit_leaves_no_active_attempt(
    db_session: Session, future_id: int, user_ids: list[UUID]
) -> None:
    """A row that no task runs would block the cleanup of the canceled index."""
    finished = create_port_attempt(
        db_session, None, future_id, port_user_id=user_ids[0]
    ).id
    mark_port_terminal(db_session, finished, PortAttemptStatus.SUCCESS)
    real_count = port_attempt_db.count_active_port_attempts

    with ThreadPoolExecutor(1) as pool:
        canceled: list[Future[object]] = []

        def _cancel() -> int:
            with get_session_with_current_tenant() as other_session:
                settings = other_session.get(SearchSettings, future_id)
                assert settings is not None
                settings.status = IndexModelStatus.PAST
                other_session.commit()
                return cancel_active_port_attempts(other_session, future_id)

        def _cancel_meanwhile(
            session: Session, settings_id: int, scope: PortScope
        ) -> int:
            # The last read before the insert: the unit has seen that the settings still
            # take attempts. The cancel must wait for the insert to commit.
            context = copy_context()
            canceled.append(pool.submit(lambda: context.run(_cancel)))
            wait(canceled, timeout=1)
            return real_count(session, settings_id, scope=scope)

        with patch.object(
            port_attempt_db, "count_active_port_attempts", _cancel_meanwhile
        ):
            port_task.start_next_user_file_port(
                MagicMock(), finished, get_current_tenant_id()
            )
        canceled[0].result(timeout=30)

    attempts = _attempts(db_session, future_id, user_ids)
    assert [a.status for a in attempts] == [
        PortAttemptStatus.SUCCESS,
        PortAttemptStatus.CANCELED,
    ]


def test_paused_tenant_does_not_continue(
    db_session: Session, future_id: int, user_ids: list[UUID]
) -> None:
    """The cloud beat skips gated and read-only tenants, so the chain stops too."""
    _tick()
    celery_app = MagicMock()
    with (
        patch.object(port_task, "MULTI_TENANT", True),
        patch.object(
            port_task,
            "fetch_ee_implementation_or_noop",
            lambda _module, name, _noop: lambda _tenant: name == "is_tenant_read_only",
        ),
    ):
        _run_unit(_attempts(db_session, future_id, user_ids)[0].id, celery_app)
    celery_app.send_task.assert_not_called()
    assert len(_attempts(db_session, future_id, user_ids)) == 1


def test_tick_and_finished_units_together_keep_the_cap(
    db_session: Session, future_id: int, user_ids: list[UUID]
) -> None:
    """Two deliveries of a finished unit and a tick, at the same time, start one unit."""
    finished = create_port_attempt(
        db_session, None, future_id, port_user_id=user_ids[0]
    ).id
    mark_port_terminal(db_session, finished, PortAttemptStatus.SUCCESS)
    tenant_id = get_current_tenant_id()
    barrier = Barrier(3)
    celery_app = MagicMock()

    def _start(chain: bool) -> None:
        CURRENT_TENANT_ID_CONTEXTVAR.set(tenant_id)
        barrier.wait(timeout=30)
        if chain:
            port_task.start_next_user_file_port(celery_app, finished, tenant_id)
        else:
            run_check_for_port(tenant_id, celery_app)

    with ThreadPoolExecutor(3) as pool:
        for future in [pool.submit(_start, chain) for chain in (True, True, False)]:
            future.result(timeout=60)

    active = [
        a
        for a in _attempts(db_session, future_id, user_ids)
        if a.status == PortAttemptStatus.NOT_STARTED
    ]
    assert len(active) == 1
    assert _sent(celery_app) == [OnyxCeleryTask.RUN_USER_FILE_PORT_ATTEMPT]


def test_tick_with_an_old_count_does_not_exceed_the_cap(
    db_session: Session, future_id: int, user_ids: list[UUID]
) -> None:
    """A tick counts the active units once and then reads thousands of users. A unit
    that starts after the count keeps its slot."""

    def _count_then_start(_db: Session, _settings_id: int, scope: str) -> int:
        if scope == "connector":
            return 0
        with get_session_with_current_tenant() as other_session:
            create_port_attempt(
                other_session, None, future_id, port_user_id=user_ids[-1]
            )
        return 0

    with patch.object(port_task, "count_active_port_attempts", _count_then_start):
        celery_app = _tick()

    celery_app.send_task.assert_not_called()
    assert len(_attempts(db_session, future_id, user_ids)) == 1


def test_a_refused_tick_does_not_try_the_other_users(
    db_session: Session, future_id: int, user_ids: list[UUID]
) -> None:
    """With thousands of users, a try for each one takes a lock for each one."""
    refused = MagicMock(return_value=None)
    with patch.object(port_task, "create_port_attempt_below_cap", refused):
        celery_app = _tick()

    refused.assert_called_once()
    celery_app.send_task.assert_not_called()
    assert _attempts(db_session, future_id, user_ids) == []


def test_a_failed_start_leaves_a_usable_session(
    db_session: Session, future_id: int, user_ids: list[UUID]
) -> None:
    """The tick goes on with the same session after a unit that it could not start."""

    def _abort_transaction(session: Session, *_: object, **__: object) -> int:
        session.execute(text("SELECT 1 / 0"))
        return 0

    with (
        patch.object(port_attempt_db, "count_active_port_attempts", _abort_transaction),
        pytest.raises(DataError),
    ):
        create_port_attempt_below_cap(
            db_session,
            None,
            future_id,
            port_user_id=user_ids[0],
            previous_attempt_id=None,
            resume_from_doc_id=None,
            up_to_doc_id=None,
            cap=1,
        )
    assert db_session.scalar(text("SELECT 1")) == 1
