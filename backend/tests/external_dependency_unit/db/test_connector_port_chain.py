"""A copied connector starts the next connector: the chain of connector port units.

The same helper continues user files (test_user_file_port_chain.py, which also covers the
cancel, the broker and the tenant rules). These tests check what differs: two units run at
once, and connectors are paused, deleted and added during the change. PortCopier is mocked.
"""

from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from threading import Barrier
from unittest.mock import MagicMock, patch
from uuid import UUID

import pytest
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.port import tasks as port_task
from onyx.background.celery.tasks.port.tasks import (
    run_check_for_port,
    run_port_attempt_task,
)
from onyx.configs.constants import (
    OnyxCeleryPriority,
    OnyxCeleryQueues,
    OnyxCeleryTask,
)
from onyx.db.connector_credential_pair import (
    fetch_indexable_standard_connector_credential_pair_ids,
)
from onyx.db.enums import (
    ConnectorCredentialPairStatus,
    IndexModelStatus,
    PortAttemptStatus,
    SwitchoverType,
)
from onyx.db.models import ConnectorCredentialPair, PortAttempt, SearchSettings
from onyx.db.port_attempt import (
    connector_ports_complete,
    create_port_attempt,
    get_port_attempts_for_future,
    mark_port_terminal,
)
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
    make_future_search_settings,
    seed_cc_pair_documents,
)

_NUM_PAIRS = 5
_CAP = 2
_RUN = OnyxCeleryTask.RUN_PORT_ATTEMPT
_ACTIVE = (PortAttemptStatus.NOT_STARTED, PortAttemptStatus.IN_PROGRESS)


@pytest.fixture
def future_id(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[int, None, None]:
    future = make_future_search_settings(db_session, use_port_flow=True)
    future.use_port_flow = True
    db_session.commit()
    settings_id = future.id
    # Connectors and users of other tests are not in the change.
    other_ids = set(
        fetch_indexable_standard_connector_credential_pair_ids(
            db_session, active_cc_pairs_only=False
        )
    )

    def _new_pairs(session: Session, active_cc_pairs_only: bool) -> list[int]:
        ids = fetch_indexable_standard_connector_credential_pair_ids(
            session, active_cc_pairs_only=active_cc_pairs_only
        )
        return [pair_id for pair_id in ids if pair_id not in other_ids]

    def _no_users(*_: object, **__: object) -> list[UUID]:
        return []

    try:
        with (
            patch.object(
                port_task,
                "fetch_indexable_standard_connector_credential_pair_ids",
                _new_pairs,
            ),
            patch.object(port_task, "fetch_port_scope_user_ids", _no_users),
            # The tests count units, so they do not follow the environment.
            patch.object(port_task, "MAX_CONCURRENT_PORT_ATTEMPTS", _CAP),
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
def pairs(
    db_session: Session,
    future_id: int,  # noqa: ARG001  # the pairs belong to this change
) -> Generator[list[ConnectorCredentialPair], None, None]:
    """Connectors with one document each. A test can add more to the list."""
    created = [make_cc_pair(db_session) for _ in range(_NUM_PAIRS)]
    for pair in created:
        seed_cc_pair_documents(db_session, pair, 1, unique=True)
    try:
        yield created
    finally:
        db_session.rollback()
        for pair in created:
            cleanup_cc_pair(db_session, pair)


def _attempts(db_session: Session, future_id: int) -> list[PortAttempt]:
    """Oldest first."""
    db_session.rollback()
    db_session.expire_all()
    return sorted(
        get_port_attempts_for_future(db_session, future_id), key=lambda a: a.id
    )


def _active(db_session: Session, future_id: int) -> list[PortAttempt]:
    return [a for a in _attempts(db_session, future_id) if a.status in _ACTIVE]


def _tick() -> MagicMock:
    celery_app = MagicMock()
    run_check_for_port(get_current_tenant_id(), celery_app)
    return celery_app


def _run_unit(attempt_id: int, copy_error: Exception | None = None) -> MagicMock:
    """Run the Celery task of one unit. Returns the mock that got its sends."""
    copier = MagicMock()
    copier.copy_doc_batch.side_effect = copy_error or (
        lambda ids, **_: (len(ids), False)
    )
    with (
        patch.object(port_task, "PortCopier", return_value=copier),
        patch.object(port_task, "_PORT_BATCH_RETRY_SLEEP_S", 0),
        patch.object(run_port_attempt_task.app, "send_task") as send_task,
    ):
        run_port_attempt_task.apply(
            kwargs={
                "port_attempt_id": attempt_id,
                "tenant_id": get_current_tenant_id(),
            },
            throw=True,
        )
    return send_task


def _sent(send_task: MagicMock) -> list[str]:
    return [call.args[0] for call in send_task.call_args_list]


def _run_until_idle(db_session: Session, future_id: int) -> list[str]:
    """Run each active unit, without a tick. Returns the names of all sends."""
    sent: list[str] = []
    while active := _active(db_session, future_id):
        assert len(active) <= _CAP
        sent += _sent(_run_unit(active[0].id))
    return sent


def _set_status(
    db_session: Session,
    pair: ConnectorCredentialPair,
    status: ConnectorCredentialPairStatus,
) -> None:
    pair.status = status
    db_session.commit()


def test_one_tick_copies_every_connector_then_asks_for_the_swap(
    db_session: Session, future_id: int, pairs: list[ConnectorCredentialPair]
) -> None:
    pair_ids = [pair.id for pair in pairs]
    _tick()
    first = _active(db_session, future_id)
    assert len(first) == _CAP

    send_task = _run_unit(first[0].id)
    assert _sent(send_task) == [_RUN]
    sent = send_task.call_args.kwargs
    assert sent["queue"] == OnyxCeleryQueues.PORT
    # Not above the first index run of a connector, which uses the same worker.
    assert sent["priority"] == OnyxCeleryPriority.HIGH
    assert not connector_ports_complete(db_session, future_id, pair_ids)

    rest = _run_until_idle(db_session, future_id)

    # Only the last unit asks for the swap check.
    assert rest == [_RUN] * (_NUM_PAIRS - _CAP - 1) + [
        OnyxCeleryTask.CHECK_FOR_INDEXING
    ]
    attempts = _attempts(db_session, future_id)
    assert sorted(a.cc_pair_id or 0 for a in attempts) == sorted(pair_ids)
    assert connector_ports_complete(db_session, future_id, pair_ids)


def test_two_units_that_end_together_keep_the_limit(
    db_session: Session, future_id: int, pairs: list[ConnectorCredentialPair]
) -> None:
    """Both finished units and a tick start at the same moment. Each free slot gets one
    unit, and no connector gets two."""
    _tick()
    finished = [a.id for a in _active(db_session, future_id)]
    for attempt_id in finished:
        mark_port_terminal(db_session, attempt_id, PortAttemptStatus.SUCCESS)
    barrier = Barrier(3)
    celery_app = MagicMock()
    tenant_id = get_current_tenant_id()

    def _start(attempt_id: int | None) -> None:
        barrier.wait(timeout=30)
        if attempt_id is None:
            run_check_for_port(tenant_id, celery_app)
        else:
            port_task.start_next_port_unit(celery_app, attempt_id, tenant_id)

    with ThreadPoolExecutor(3) as pool:
        futures = [
            pool.submit(copy_context().run, _start, attempt_id)
            for attempt_id in (*finished, None)
        ]
        for future in futures:
            future.result(timeout=60)

    assert len(_active(db_session, future_id)) == _CAP
    assert _sent(celery_app.send_task) == [_RUN] * _CAP
    started = [a.cc_pair_id for a in _attempts(db_session, future_id)]
    assert len(started) == len(set(started)) == 2 * _CAP
    assert len(pairs) > len(started)


def test_a_failed_copy_frees_its_slot_for_the_tick(
    db_session: Session, future_id: int, pairs: list[ConnectorCredentialPair]
) -> None:
    """The other chain goes on with one unit at a time. The run is not complete until
    the tick has retried the failed connector."""
    pair_ids = [pair.id for pair in pairs]
    _tick()
    failing, other = _active(db_session, future_id)
    failed_pair_id = failing.cc_pair_id
    other_id = other.id
    _run_unit(failing.id, copy_error=RuntimeError("rate limit")).assert_not_called()
    assert [a.id for a in _active(db_session, future_id)] == [other_id]

    _run_until_idle(db_session, future_id)
    assert not connector_ports_complete(db_session, future_id, pair_ids)

    assert _sent(_tick().send_task) == [_RUN]
    assert [a.cc_pair_id for a in _active(db_session, future_id)] == [failed_pair_id]
    assert _run_until_idle(db_session, future_id) == [OnyxCeleryTask.CHECK_FOR_INDEXING]
    assert connector_ports_complete(db_session, future_id, pair_ids)


@pytest.mark.parametrize(
    "switchover", [SwitchoverType.REINDEX, SwitchoverType.ACTIVE_ONLY]
)
def test_connectors_that_change_during_the_copies(
    switchover: SwitchoverType,
    db_session: Session,
    future_id: int,
    pairs: list[ConnectorCredentialPair],
) -> None:
    """The chain follows the rules of the tick: a deleted connector is not copied, a
    paused one only if the change includes it, and a new one is copied."""
    future = db_session.get(SearchSettings, future_id)
    assert future is not None
    future.switchover_type = switchover
    db_session.commit()
    _tick()
    started = {a.cc_pair_id for a in _active(db_session, future_id)}
    paused, deleted, untouched = [pair for pair in pairs if pair.id not in started]
    _set_status(db_session, paused, ConnectorCredentialPairStatus.PAUSED)
    _set_status(db_session, deleted, ConnectorCredentialPairStatus.DELETING)
    added = make_cc_pair(db_session)
    pairs.append(added)

    _run_until_idle(db_session, future_id)

    expected = started | {untouched.id, added.id}
    if switchover == SwitchoverType.REINDEX:
        expected.add(paused.id)
    copied = {a.cc_pair_id for a in _attempts(db_session, future_id)}
    assert copied == expected


def test_a_second_change_stops_the_chain_of_the_first(
    db_session: Session, future_id: int, pairs: list[ConnectorCredentialPair]
) -> None:
    attempt_id = create_port_attempt(db_session, pairs[0].id, future_id).id
    mark_port_terminal(db_session, attempt_id, PortAttemptStatus.SUCCESS)
    future = db_session.get(SearchSettings, future_id)
    assert future is not None
    future.status = IndexModelStatus.PAST
    db_session.commit()

    _run_unit(attempt_id).assert_not_called()

    assert len(_attempts(db_session, future_id)) == 1


def test_chain_gives_its_slot_to_waiting_documents(
    db_session: Session, future_id: int, pairs: list[ConnectorCredentialPair]
) -> None:
    """A batch of live indexing gets the thread. The tick starts the next connector, and
    the last unit still asks for the swap."""
    _tick()
    first, second = _active(db_session, future_id)
    with patch.object(
        port_task,
        "celery_get_queue_length",
        lambda queue, _: int(queue == OnyxCeleryQueues.DOCPROCESSING),
    ):
        assert _sent(_run_unit(first.id)) == []
        assert _sent(_run_unit(second.id)) == []
        sent: list[str] = []
        while _sent(_tick().send_task):
            sent += _run_until_idle(db_session, future_id)

    assert sent == [OnyxCeleryTask.CHECK_FOR_INDEXING]
    attempts = _attempts(db_session, future_id)
    assert sorted(a.cc_pair_id or 0 for a in attempts) == sorted(p.id for p in pairs)
    assert {a.status for a in attempts} == {PortAttemptStatus.SUCCESS}


def test_a_copy_that_waits_for_a_thread_does_not_stop_the_other_chain(
    db_session: Session, future_id: int, pairs: list[ConnectorCredentialPair]
) -> None:
    """The worker has not taken the second unit yet when the first one ends."""
    assert len(pairs) > _CAP
    _tick()
    first = _active(db_session, future_id)[0]
    with patch.object(
        port_task,
        "celery_get_queue_length",
        lambda queue, _: int(queue == OnyxCeleryQueues.PORT),
    ):
        assert _sent(_run_unit(first.id)) == [_RUN]
    assert len(_active(db_session, future_id)) == _CAP
