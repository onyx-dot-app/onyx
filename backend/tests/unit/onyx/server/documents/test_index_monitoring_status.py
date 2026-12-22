from datetime import datetime, timezone
from types import SimpleNamespace
from typing import cast

from onyx.connectors.capability_checks.indexing_hold_models import IndexingHold
from onyx.db.enums import ConnectorCredentialPairStatus, IndexingStatus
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


def test_deleting_and_paused_outrank_all() -> None:
    assert (
        _connector_status(
            _pair(
                ConnectorCredentialPairStatus.DELETING,
                in_repeated_error_state=True,
            ),
            _attempt(IndexingStatus.IN_PROGRESS),
            permission_sync_state="failed_repeated",
        )
        == IndexingConnectorStatus.DELETING
    )
    assert (
        _connector_status(
            _pair(
                ConnectorCredentialPairStatus.PAUSED,
                in_repeated_error_state=True,
            ),
            _attempt(IndexingStatus.FAILED),
            group_sync_state="failed_repeated",
        )
        == IndexingConnectorStatus.PAUSED
    )


def test_hard_stop_failed_outranks_live_run() -> None:
    assert (
        _connector_status(
            _pair(ConnectorCredentialPairStatus.INVALID),
            _attempt(IndexingStatus.IN_PROGRESS),
        )
        == IndexingConnectorStatus.FAILED
    )
    hold = IndexingHold(
        reason="required_checks_failed",
        failed_checks=[],
        index_attempt_id=None,
    )
    assert (
        _connector_status(
            _pair(ConnectorCredentialPairStatus.SCHEDULED),
            _attempt(IndexingStatus.NOT_STARTED),
            indexing_hold=hold,
        )
        == IndexingConnectorStatus.FAILED
    )
    checks_running = IndexingHold(
        reason="checks_running",
        failed_checks=[],
        index_attempt_id=None,
    )
    assert (
        _connector_status(
            _pair(ConnectorCredentialPairStatus.SCHEDULED),
            _attempt(IndexingStatus.NOT_STARTED),
            indexing_hold=checks_running,
        )
        == IndexingConnectorStatus.SCHEDULED
    )


def test_live_retry_outranks_repeated_failure() -> None:
    assert (
        _connector_status(
            _pair(
                ConnectorCredentialPairStatus.ACTIVE,
                in_repeated_error_state=True,
            ),
            _attempt(IndexingStatus.IN_PROGRESS),
            permission_sync_state="failed_repeated",
        )
        == IndexingConnectorStatus.INDEXING
    )


def test_active_stays_indexed_on_transient_or_syncing_states() -> None:
    active = _pair(ConnectorCredentialPairStatus.ACTIVE)
    assert (
        _connector_status(active, _attempt(IndexingStatus.FAILED))
        == IndexingConnectorStatus.INDEXED
    )
    assert (
        _connector_status(active, _attempt(IndexingStatus.NOT_STARTED))
        == IndexingConnectorStatus.INDEXED
    )
    assert (
        _connector_status(active, _attempt(IndexingStatus.CANCELED))
        == IndexingConnectorStatus.INDEXED
    )
    assert (
        _connector_status(
            active,
            _attempt(IndexingStatus.SUCCESS),
            permission_sync_state="syncing",
        )
        == IndexingConnectorStatus.INDEXED
    )
    assert (
        _connector_status(
            active,
            _attempt(IndexingStatus.SUCCESS),
            permission_sync_state="failed_transient",
        )
        == IndexingConnectorStatus.INDEXED
    )
    assert (
        _connector_status(
            active,
            _attempt(IndexingStatus.SUCCESS),
            group_sync_state="failed_transient",
        )
        == IndexingConnectorStatus.INDEXED
    )


def test_repeated_or_initial_failures_escalate_to_failed() -> None:
    active = _pair(ConnectorCredentialPairStatus.ACTIVE)
    assert (
        _connector_status(
            active,
            _attempt(IndexingStatus.SUCCESS),
            permission_sync_state="failed_repeated",
        )
        == IndexingConnectorStatus.FAILED
    )
    assert (
        _connector_status(
            active,
            _attempt(IndexingStatus.SUCCESS),
            group_sync_state="failed_repeated",
        )
        == IndexingConnectorStatus.FAILED
    )
    assert (
        _connector_status(
            _pair(ConnectorCredentialPairStatus.INITIAL_INDEXING),
            _attempt(IndexingStatus.FAILED),
        )
        == IndexingConnectorStatus.FAILED
    )
    assert (
        _connector_status(
            _pair(
                ConnectorCredentialPairStatus.ACTIVE,
                in_repeated_error_state=True,
            ),
            _attempt(IndexingStatus.SUCCESS),
        )
        == IndexingConnectorStatus.FAILED
    )


def test_classify_sync_failure() -> None:
    now = datetime.now(timezone.utc)
    assert _classify_sync_failure(0, None) is None
    assert _classify_sync_failure(0, now) is None
    # Never succeeded -> even 1 failure is treated as initial failure (failed_repeated).
    assert _classify_sync_failure(1, None) == "failed_repeated"
    # Previously succeeded -> below threshold is transient, at threshold is repeated.
    assert _classify_sync_failure(1, now) == "failed_transient"
    assert (
        _classify_sync_failure(REPEATED_SYNC_FAILURE_THRESHOLD - 1, now)
        == "failed_transient"
    )
    assert (
        _classify_sync_failure(REPEATED_SYNC_FAILURE_THRESHOLD, now)
        == "failed_repeated"
    )
