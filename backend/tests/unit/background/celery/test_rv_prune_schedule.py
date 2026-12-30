"""The scheduled prune of personal index user pairs: a stable offset per pair,
and a 30-day default when the template sets no prune_freq."""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from onyx.background.celery.tasks.pruning.tasks import _is_pruning_due, prune_offset
from onyx.configs.constants import PERSONAL_INDEX_DEFAULT_PRUNE_FREQ_S, DocumentSource
from onyx.db.enums import (
    AccessType,
    CCPairRole,
    CCPairRunKind,
    ConnectorCredentialPairStatus,
)
from onyx.db.models import Connector, ConnectorCredentialPair
from onyx.server.documents.cc_pair import _cc_pair_run_kinds

_CC_PAIR_API = "onyx.server.documents.cc_pair"
_PRUNING_TASKS = "onyx.background.celery.tasks.pruning.tasks"

DAY = 24 * 3600
NOW = datetime.now(timezone.utc)


def _pair(
    cc_pair_id: int,
    role: CCPairRole,
    prune_freq: int | None,
    last_pruned: datetime | None,
) -> ConnectorCredentialPair:
    connector = Connector(prune_freq=prune_freq, time_created=NOW - timedelta(days=400))
    return ConnectorCredentialPair(
        id=cc_pair_id,
        connector=connector,
        role=role,
        access_type=(
            AccessType.PERSONAL if role == CCPairRole.USER else AccessType.PUBLIC
        ),
        status=ConnectorCredentialPairStatus.ACTIVE,
        last_pruned=last_pruned,
        last_successful_index_time=NOW - timedelta(days=1),
        prune_requested_at=None,
    )


def test_prune_offset_is_stable_and_within_the_interval() -> None:
    offsets = [prune_offset(cc_pair_id, 30 * DAY) for cc_pair_id in range(1, 201)]
    assert all(timedelta(0) <= offset < timedelta(days=30) for offset in offsets)
    # A hash, not the id: neighbors do not get neighboring offsets, and the
    # pairs spread over the interval.
    assert len(set(offsets)) == len(offsets)
    assert max(offsets) - min(offsets) > timedelta(days=25)
    # sha256 of "7": the same in every process (Python's hash() is salted).
    assert prune_offset(7, 30 * DAY) == prune_offset(7, 30 * DAY)
    assert prune_offset(7, 30 * DAY).total_seconds() == (
        int.from_bytes(
            bytes.fromhex(
                "7902699be42c8a8e46fbbb4501726517e86b22c56a189f7625a6da49081b2451"
            )[:8],
            "big",
        )
        % (30 * DAY)
    )
    assert prune_offset(7, 0) == timedelta(0)


@pytest.mark.parametrize("cc_pair_id", [1, 2, 3, 42, 1000])
def test_user_pair_is_due_after_the_interval_plus_its_offset(cc_pair_id: int) -> None:
    offset = prune_offset(cc_pair_id, 30 * DAY)
    due_at = timedelta(days=30) + offset

    before = _pair(
        cc_pair_id, CCPairRole.USER, 30 * DAY, NOW - due_at + timedelta(minutes=5)
    )
    after = _pair(
        cc_pair_id, CCPairRole.USER, 30 * DAY, NOW - due_at - timedelta(minutes=5)
    )

    assert not _is_pruning_due(before)
    assert _is_pruning_due(after)


def test_standard_pair_has_no_offset() -> None:
    pair = _pair(5, CCPairRole.STANDARD, 30 * DAY, NOW - timedelta(days=30, minutes=1))
    assert _is_pruning_due(pair)


def test_template_without_prune_freq_uses_the_default() -> None:
    assert PERSONAL_INDEX_DEFAULT_PRUNE_FREQ_S == 30 * DAY
    long_ago = NOW - timedelta(days=61)
    # 30 days plus an offset under 30 days: due after 60 days at the latest.
    assert _is_pruning_due(_pair(9, CCPairRole.USER, None, long_ago))
    assert not _is_pruning_due(
        _pair(9, CCPairRole.USER, None, NOW - timedelta(days=29))
    )
    # A pair that is not a user pair keeps today's rule: no prune_freq, no prune.
    assert not _is_pruning_due(_pair(9, CCPairRole.STANDARD, None, long_ago))


def test_run_kinds_list_the_default_prune_of_a_user_pair() -> None:
    pair = _pair(9, CCPairRole.USER, None, None)
    pair.connector.source = DocumentSource.MOCK_CONNECTOR
    with (
        patch(f"{_CC_PAIR_API}.fetch_latest_sync_record", return_value=None),
        # The template has no content pair: the user pair is not listing-only.
        patch(f"{_PRUNING_TASKS}.listing_only_content_pair", return_value=None),
    ):
        user_kinds = _cc_pair_run_kinds(MagicMock(), pair)
        pair.role = CCPairRole.STANDARD
        standard_kinds = _cc_pair_run_kinds(MagicMock(), pair)
    assert CCPairRunKind.PRUNING in user_kinds
    assert CCPairRunKind.PRUNING not in standard_kinds
