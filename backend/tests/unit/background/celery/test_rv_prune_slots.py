"""Prune slots: personal index user pairs prune up to
USER_PAIR_PRUNE_CONCURRENCY at one time, the most overdue first, and the
other pairs keep one prune at a time, as before."""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from onyx.background.celery.tasks.pruning import tasks as pruning_tasks
from onyx.db.enums import CCPairRole

_NOW = datetime.now(timezone.utc)
_USER_IDS = {10, 11, 12}


def _pair(cc_pair_id: int) -> MagicMock:
    pair = MagicMock(id=cc_pair_id, prune_requested_at=None)
    pair.role = CCPairRole.USER if cc_pair_id in _USER_IDS else CCPairRole.STANDARD
    return pair


def _slot_free(cc_pair_id: int, active_ids: list[int], limit: int = 2) -> bool:
    redis_connector = MagicMock()
    redis_connector.prune.get_active_cc_pair_ids.return_value = active_ids
    with (
        patch.object(pruning_tasks, "USER_PAIR_PRUNE_CONCURRENCY", limit),
        patch.object(pruning_tasks, "ALLOW_SIMULTANEOUS_PRUNING", False),
        patch.object(
            pruning_tasks,
            "get_user_pair_ids",
            side_effect=lambda _db, ids: {i for i in ids if i in _USER_IDS},
        ),
    ):
        return pruning_tasks._prune_slot_free(
            MagicMock(), redis_connector, _pair(cc_pair_id)
        )


@pytest.mark.parametrize(
    ("active_ids", "free"),
    [
        ([], True),
        ([2], False),
        # A fence whose pair is gone counts as another pair.
        ([99], False),
        ([10, 11], True),
        ([10, 2], False),
    ],
)
def test_other_pairs_keep_one_prune_at_a_time(
    active_ids: list[int], free: bool
) -> None:
    assert _slot_free(1, active_ids) is free


@pytest.mark.parametrize(
    ("active_ids", "free"),
    [
        ([], True),
        ([2], True),
        ([10], True),
        ([10, 11], False),
        ([10, 11, 2], False),
    ],
)
def test_user_pairs_have_their_own_slots(active_ids: list[int], free: bool) -> None:
    assert _slot_free(12, active_ids) is free


def test_allow_simultaneous_pruning_frees_every_slot() -> None:
    redis_connector = MagicMock()
    with patch.object(pruning_tasks, "ALLOW_SIMULTANEOUS_PRUNING", True):
        assert pruning_tasks._prune_slot_free(MagicMock(), redis_connector, _pair(1))
    redis_connector.prune.get_active_cc_pair_ids.assert_not_called()


def test_due_prunes_dispatch_other_pairs_in_order_then_the_most_overdue_users() -> None:
    # 10 is the least overdue user pair, 12 the most.
    due_at = {
        1: _NOW - timedelta(days=1),
        2: _NOW - timedelta(days=9),
        10: _NOW - timedelta(hours=1),
        11: _NOW - timedelta(days=3),
        12: _NOW - timedelta(days=5),
    }
    dispatched: list[int] = []
    user_slots = iter([True, True, False])
    with (
        patch.object(
            pruning_tasks,
            "get_connector_credential_pair_from_id",
            side_effect=lambda db_session, cc_pair_id: _pair(cc_pair_id),  # noqa: ARG005
        ),
        patch.object(pruning_tasks, "get_session_with_current_tenant"),
        patch.object(pruning_tasks, "RedisConnector") as redis_connector,
        patch.object(
            pruning_tasks, "_prune_due_at", side_effect=lambda pair: due_at[pair.id]
        ),
        patch.object(pruning_tasks, "has_scheduled_prune", return_value=True),
        patch.object(
            pruning_tasks, "_prune_slot_free", side_effect=lambda *_: next(user_slots)
        ),
        patch.object(
            pruning_tasks,
            "_dispatch_scheduled_prune",
            side_effect=lambda _app, pair, *_: dispatched.append(pair.id) or True,
        ),
    ):
        redis_connector.return_value.prune.in_failure_backoff = False
        started = pruning_tasks._dispatch_due_prunes(
            MagicMock(), MagicMock(), "tenant", MagicMock(), [12, 2, 10, 1, 11]
        )

    assert started
    # The other pairs in ID order, as before. Then the user pairs, the most
    # overdue first, until their slots are full.
    assert dispatched == [2, 1, 12, 11]


def test_a_listing_only_user_pair_is_not_dispatched() -> None:
    dispatched: list[int] = []
    with (
        patch.object(
            pruning_tasks,
            "get_connector_credential_pair_from_id",
            side_effect=lambda db_session, cc_pair_id: _pair(cc_pair_id),  # noqa: ARG005
        ),
        patch.object(pruning_tasks, "get_session_with_current_tenant"),
        patch.object(pruning_tasks, "RedisConnector") as redis_connector,
        patch.object(pruning_tasks, "_prune_due_at", return_value=_NOW),
        patch.object(pruning_tasks, "has_scheduled_prune", return_value=False),
        patch.object(pruning_tasks, "_prune_slot_free", return_value=True),
        patch.object(
            pruning_tasks,
            "_dispatch_scheduled_prune",
            side_effect=lambda _app, pair, *_: dispatched.append(pair.id) or True,
        ),
    ):
        redis_connector.return_value.prune.in_failure_backoff = False
        pruning_tasks._dispatch_due_prunes(
            MagicMock(), MagicMock(), "tenant", MagicMock(), [10]
        )
    assert dispatched == []
