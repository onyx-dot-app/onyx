from datetime import datetime, timezone
from types import SimpleNamespace
from typing import cast

from onyx.connectors.capability_checks.indexing_hold_models import IndexingHoldReason
from onyx.db.enums import (
    ConnectorCredentialPairStatus,
    ConnectorSyncState,
    IndexingStatus,
)
from onyx.db.models import ConnectorCredentialPair, IndexAttempt
from onyx.db.permission_sync_attempt import (
    REPEATED_SYNC_FAILURE_THRESHOLD,
    _classify_sync_failure,
)
from onyx.server.documents.index_monitoring import _connector_status
from onyx.server.documents.models import IndexingConnectorStatus


def _pair(
    status: ConnectorCredentialPairStatus,
    *,
    in_repeated_error_state: bool = False,
) -> ConnectorCredentialPair:
    return cast(
        ConnectorCredentialPair,
        SimpleNamespace(
            status=status,
            in_repeated_error_state=in_repeated_error_state,
        ),
    )


def _attempt(status: IndexingStatus) -> IndexAttempt:
    return cast(IndexAttempt, SimpleNamespace(status=status))


def _status(
    cc_pair: ConnectorCredentialPair,
    latest: IndexAttempt | None,
    *,
    indexing_hold_reason: IndexingHoldReason | None = None,
    permission_sync_state: ConnectorSyncState | None = None,
    group_sync_state: ConnectorSyncState | None = None,
) -> IndexingConnectorStatus:
    return _connector_status(
        cc_pair,
        latest,
        indexing_hold_reason=indexing_hold_reason,
        permission_sync_state=permission_sync_state,
        group_sync_state=group_sync_state,
    )


def test_deleting_and_paused_outrank_all() -> None:
    assert (
        _status(
            _pair(
                ConnectorCredentialPairStatus.DELETING,
                in_repeated_error_state=True,
            ),
            _attempt(IndexingStatus.IN_PROGRESS),
            permission_sync_state=ConnectorSyncState.FAILED_ESCALATED,
        )
        == IndexingConnectorStatus.DELETING
    )
    assert (
        _status(
            _pair(
                ConnectorCredentialPairStatus.PAUSED,
                in_repeated_error_state=True,
            ),
            _attempt(IndexingStatus.FAILED),
            group_sync_state=ConnectorSyncState.FAILED_ESCALATED,
        )
        == IndexingConnectorStatus.PAUSED
    )


def test_hard_stop_failed_outranks_live_run() -> None:
    assert (
        _status(
            _pair(ConnectorCredentialPairStatus.INVALID),
            _attempt(IndexingStatus.IN_PROGRESS),
        )
        == IndexingConnectorStatus.FAILED
    )
    assert (
        _status(
            _pair(ConnectorCredentialPairStatus.SCHEDULED),
            _attempt(IndexingStatus.NOT_STARTED),
            indexing_hold_reason=IndexingHoldReason.REQUIRED_CHECKS_FAILED,
        )
        == IndexingConnectorStatus.FAILED
    )
    assert (
        _status(
            _pair(ConnectorCredentialPairStatus.SCHEDULED),
            _attempt(IndexingStatus.NOT_STARTED),
            indexing_hold_reason=IndexingHoldReason.CHECKS_RUNNING,
        )
        == IndexingConnectorStatus.SCHEDULED
    )


def test_live_retry_outranks_repeated_failure() -> None:
    assert (
        _status(
            _pair(
                ConnectorCredentialPairStatus.ACTIVE,
                in_repeated_error_state=True,
            ),
            _attempt(IndexingStatus.IN_PROGRESS),
            permission_sync_state=ConnectorSyncState.FAILED_ESCALATED,
        )
        == IndexingConnectorStatus.INDEXING
    )


def test_active_stays_indexed_on_transient_or_syncing_states() -> None:
    active = _pair(ConnectorCredentialPairStatus.ACTIVE)
    assert (
        _status(active, _attempt(IndexingStatus.FAILED))
        == IndexingConnectorStatus.INDEXED
    )
    assert (
        _status(active, _attempt(IndexingStatus.NOT_STARTED))
        == IndexingConnectorStatus.INDEXED
    )
    assert (
        _status(active, _attempt(IndexingStatus.CANCELED))
        == IndexingConnectorStatus.INDEXED
    )
    assert (
        _status(
            active,
            _attempt(IndexingStatus.SUCCESS),
            permission_sync_state=ConnectorSyncState.SYNCING,
        )
        == IndexingConnectorStatus.INDEXED
    )
    assert (
        _status(
            active,
            _attempt(IndexingStatus.SUCCESS),
            permission_sync_state=ConnectorSyncState.FAILED_TRANSIENT,
        )
        == IndexingConnectorStatus.INDEXED
    )
    assert (
        _status(
            active,
            _attempt(IndexingStatus.SUCCESS),
            group_sync_state=ConnectorSyncState.FAILED_TRANSIENT,
        )
        == IndexingConnectorStatus.INDEXED
    )


def test_repeated_or_initial_failures_escalate_to_failed() -> None:
    active = _pair(ConnectorCredentialPairStatus.ACTIVE)
    assert (
        _status(
            active,
            _attempt(IndexingStatus.SUCCESS),
            permission_sync_state=ConnectorSyncState.FAILED_ESCALATED,
        )
        == IndexingConnectorStatus.FAILED
    )
    assert (
        _status(
            active,
            _attempt(IndexingStatus.SUCCESS),
            group_sync_state=ConnectorSyncState.FAILED_ESCALATED,
        )
        == IndexingConnectorStatus.FAILED
    )
    assert (
        _status(
            _pair(ConnectorCredentialPairStatus.INITIAL_INDEXING),
            _attempt(IndexingStatus.FAILED),
        )
        == IndexingConnectorStatus.FAILED
    )
    assert (
        _status(
            _pair(
                ConnectorCredentialPairStatus.ACTIVE,
                in_repeated_error_state=True,
            ),
            _attempt(IndexingStatus.SUCCESS),
        )
        == IndexingConnectorStatus.FAILED
    )


def test_classify_sync_failure_thresholds() -> None:
    now = datetime.now(timezone.utc)
    assert _classify_sync_failure(0, None) is None
    assert _classify_sync_failure(0, now) is None
    assert _classify_sync_failure(1, None) == ConnectorSyncState.FAILED_ESCALATED
    assert _classify_sync_failure(1, now) == ConnectorSyncState.FAILED_TRANSIENT
    assert (
        _classify_sync_failure(REPEATED_SYNC_FAILURE_THRESHOLD - 1, now)
        == ConnectorSyncState.FAILED_TRANSIENT
    )
    assert (
        _classify_sync_failure(REPEATED_SYNC_FAILURE_THRESHOLD, now)
        == ConnectorSyncState.FAILED_ESCALATED
    )
