"""The indexing check runs every 15 seconds. Its statement count does not grow
with the pairs that are not due, and it still starts each pair that is."""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from celery import Celery
from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.docprocessing import tasks
from onyx.configs.constants import OnyxRedisLocks, OnyxRedisSignals
from onyx.db.enums import (
    ConnectorCredentialPairStatus,
    IndexingMode,
    IndexingStatus,
    SwitchoverType,
)
from onyx.db.index_attempt import (
    get_recent_attempts_by_cc_pair,
    get_recent_attempts_for_cc_pair,
)
from onyx.db.models import ConnectorCredentialPair, IndexAttempt, SearchSettings
from onyx.db.search_settings import get_current_search_settings
from onyx.redis.redis_pool import get_redis_client
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair_and_attempts,
    make_cc_pair,
    make_index_attempt,
)

pytestmark = pytest.mark.usefixtures("tenant_context", "isolated_check")

_DAY_SECONDS = 24 * 60 * 60


@pytest.fixture
def isolated_check(
    tenant_context: None,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[None, None, None]:
    """Own beat lock, no reindex, no validation, and no real Celery sends. The
    hourly full check is not due."""
    monkeypatch.setattr(
        OnyxRedisLocks, "CHECK_INDEXING_BEAT_LOCK", f"idle-check-test-{uuid4()}"
    )
    for name in (
        "validate_active_indexing_attempts",
        "fail_inconsistent_index_attempts",
        "heal_resolved_repeated_error_states",
    ):
        monkeypatch.setattr(tasks, name, MagicMock())
    monkeypatch.setattr(
        tasks, "check_and_perform_index_swap", MagicMock(return_value=None)
    )
    monkeypatch.setattr(
        tasks, "get_secondary_search_settings", lambda _db_session: None
    )
    monkeypatch.setattr(tasks, "get_active_index_attempts", lambda _db_session: [])
    monkeypatch.setattr(Celery, "send_task", MagicMock())
    signal = f"idle-check-test-{uuid4()}"
    monkeypatch.setattr(OnyxRedisSignals, "BLOCK_FULL_INDEXING_CHECK", signal)
    get_redis_client().set(signal, 1, ex=600)
    yield
    get_redis_client().delete(signal)


@pytest.fixture
def cc_pairs(
    db_session: Session,
) -> Generator[list[ConnectorCredentialPair], None, None]:
    """Pairs that a run indexed one hour ago and that are due once a day."""
    pairs = [make_cc_pair(db_session) for _ in range(6)]
    hour_ago = datetime.now(timezone.utc) - timedelta(hours=1)
    for pair in pairs:
        pair.connector.refresh_freq = _DAY_SECONDS
        make_index_attempt(
            db_session, pair, IndexingStatus.SUCCESS, hour_ago, hour_ago
        ).time_updated = hour_ago
    db_session.commit()
    yield pairs
    for pair in pairs:
        cleanup_cc_pair_and_attempts(db_session, pair)


def _run_check(
    monkeypatch: pytest.MonkeyPatch, pairs: list[ConnectorCredentialPair]
) -> int:
    """Runs the beat for these pairs only. Returns how many attempts it started."""
    pair_ids = [pair.id for pair in pairs]
    monkeypatch.setattr(
        tasks,
        "fetch_indexable_standard_connector_credential_pair_ids",
        lambda _db_session, active_cc_pairs_only: pair_ids,  # noqa: ARG005
    )
    result = tasks.check_for_indexing.apply(
        kwargs={"tenant_id": get_current_tenant_id()}
    )
    assert result.successful(), result.traceback
    assert isinstance(result.result, int)
    return result.result


def test_statement_count_does_not_grow_with_idle_pairs(
    cc_pairs: list[ConnectorCredentialPair],
    executed_sql: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    counts = []
    for pairs in (cc_pairs[:1], cc_pairs):
        executed_sql.clear()
        assert _run_check(monkeypatch, pairs) == 0
        counts.append(len(executed_sql))

    assert counts[0] == counts[1]


def test_starts_due_pairs_and_leaves_the_others(
    db_session: Session,
    cc_pairs: list[ConnectorCredentialPair],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refresh_due, triggered, trigger_but_running, requested, paused, idle = cc_pairs
    refresh_due.connector.refresh_freq = 60
    triggered.indexing_trigger = IndexingMode.UPDATE
    trigger_but_running.indexing_trigger = IndexingMode.UPDATE
    requested.full_reindex_requested_at = datetime.now(timezone.utc)
    paused.connector.refresh_freq = 60
    paused.status = ConnectorCredentialPairStatus.PAUSED
    now = datetime.now(timezone.utc)
    make_index_attempt(
        db_session, trigger_but_running, IndexingStatus.IN_PROGRESS, now, None
    )

    assert _run_check(monkeypatch, cc_pairs) == 3

    started = db_session.scalars(
        select(IndexAttempt.connector_credential_pair_id).where(
            IndexAttempt.connector_credential_pair_id.in_([p.id for p in cc_pairs]),
            IndexAttempt.status == IndexingStatus.NOT_STARTED,
        )
    ).all()
    assert sorted(started) == sorted([refresh_due.id, triggered.id, requested.id])
    assert idle.id not in started


def test_primary_starts_when_the_secondary_check_is_stopped(
    db_session: Session,
    cc_pairs: list[ConnectorCredentialPair],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    due = cc_pairs[0]
    due.indexing_trigger = IndexingMode.UPDATE
    db_session.commit()
    secondary = MagicMock(switchover_type=SwitchoverType.REINDEX)
    monkeypatch.setattr(
        tasks, "get_secondary_search_settings", lambda _db_session: secondary
    )
    without_idle = tasks._without_idle_cc_pairs

    def fail_for_secondary(
        session: Session, settings: SearchSettings, *args: Any, **kwargs: Any
    ) -> list[int]:
        if settings is secondary:
            raise SoftTimeLimitExceeded
        return without_idle(session, settings, *args, **kwargs)

    monkeypatch.setattr(tasks, "_without_idle_cc_pairs", fail_for_secondary)

    _run_check(monkeypatch, cc_pairs)

    started = db_session.scalars(
        select(IndexAttempt.connector_credential_pair_id).where(
            IndexAttempt.connector_credential_pair_id == due.id,
            IndexAttempt.status == IndexingStatus.NOT_STARTED,
        )
    ).all()
    assert started == [due.id]


def test_full_check_starts_and_logs_a_pair_that_the_filter_left_out(
    db_session: Session,
    cc_pairs: list[ConnectorCredentialPair],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    due = cc_pairs[0]
    due.connector.refresh_freq = 60
    db_session.commit()
    monkeypatch.setattr(tasks, "_without_idle_cc_pairs", MagicMock(return_value=[]))
    log_error = MagicMock()
    monkeypatch.setattr(tasks.task_logger, "error", log_error)

    assert _run_check(monkeypatch, cc_pairs) == 0
    log_error.assert_not_called()

    signal = OnyxRedisSignals.BLOCK_FULL_INDEXING_CHECK
    get_redis_client().delete(signal)
    assert _run_check(monkeypatch, cc_pairs) == 1

    (message,) = [call.args[0] for call in log_error.call_args_list]
    assert f"cc_pair={due.id} reason=due" in message
    interval = tasks.FULL_INDEXING_CHECK_INTERVAL_SECONDS
    assert 0 < get_redis_client().ttl(signal) <= interval


@pytest.mark.parametrize("filter_fails", [False, True])
@pytest.mark.parametrize(
    "filter_name", ["_cc_pair_ids_entering_error_state", "_without_idle_cc_pairs"]
)
def test_failed_filter_gives_the_unfiltered_result(
    db_session: Session,
    cc_pairs: list[ConnectorCredentialPair],
    monkeypatch: pytest.MonkeyPatch,
    filter_name: str,
    filter_fails: bool,
) -> None:
    due, failing, *_idle = cc_pairs
    due.connector.refresh_freq = 60
    now = datetime.now(timezone.utc)
    for minutes_ago in range(5):
        started = now - timedelta(minutes=minutes_ago)
        make_index_attempt(db_session, failing, IndexingStatus.FAILED, started, started)
    pair_ids = [pair.id for pair in cc_pairs]
    bulk_filter = MagicMock(
        side_effect=RuntimeError("one bad pair") if filter_fails else None,
        return_value=pair_ids,
    )
    monkeypatch.setattr(tasks, filter_name, bulk_filter)
    send_task = MagicMock()
    monkeypatch.setattr(Celery, "send_task", send_task)

    assert _run_check(monkeypatch, cc_pairs) == 1

    bulk_filter.assert_called_once()
    assert [
        call.kwargs["kwargs"]["cc_pair_id"] for call in send_task.call_args_list
    ] == [due.id]
    db_session.expire_all()
    assert [pair.id for pair in cc_pairs if pair.in_repeated_error_state] == [
        failing.id
    ]


def test_flags_only_the_pair_with_a_failed_streak(
    db_session: Session,
    cc_pairs: list[ConnectorCredentialPair],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    failing, almost_failing, *_healthy = cc_pairs
    now = datetime.now(timezone.utc)
    for pair, failures in ((failing, 5), (almost_failing, 4)):
        for minutes_ago in range(failures):
            started = now - timedelta(minutes=minutes_ago)
            make_index_attempt(
                db_session, pair, IndexingStatus.FAILED, started, started
            )

    _run_check(monkeypatch, cc_pairs)

    db_session.expire_all()
    assert [pair.id for pair in cc_pairs if pair.in_repeated_error_state] == [
        failing.id
    ]


def test_bulk_recent_attempts_match_the_single_pair_query(
    db_session: Session, cc_pairs: list[ConnectorCredentialPair]
) -> None:
    pair = cc_pairs[0]
    now = datetime.now(timezone.utc)
    for minutes_ago in range(3):
        started = now - timedelta(minutes=minutes_ago)
        make_index_attempt(db_session, pair, IndexingStatus.FAILED, started, started)
    make_index_attempt(
        db_session, pair, IndexingStatus.SUCCESS, now, now, is_backfill=True
    )
    settings_id = get_current_search_settings(db_session).id
    pair_ids = [pair.id for pair in cc_pairs]

    bulk = get_recent_attempts_by_cc_pair(db_session, pair_ids, settings_id, limit=2)

    assert {
        pair_id: [attempt.id for attempt in attempts]
        for pair_id, attempts in bulk.items()
    } == {
        pair_id: [
            attempt.id
            for attempt in get_recent_attempts_for_cc_pair(
                pair_id, settings_id, limit=2, db_session=db_session
            )
        ]
        for pair_id in pair_ids
    }
