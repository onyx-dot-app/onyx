"""A pair keeps every permission sync and group sync, so the admin pages that
poll the state of the syncs must not read more rows when the history grows."""

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from sqlalchemy import event, insert, text
from sqlalchemy.orm import Session

from onyx.configs.constants import DocumentSource
from onyx.db.cc_pair_runs import count_matching_runs, get_cc_pair_run_page
from onyx.db.cc_pair_runs_models import CCPairRunFilter
from onyx.db.enums import (
    AccessType,
    CCPairRunErrors,
    CCPairRunKind,
    CCPairRunStatusGroup,
    ConnectorSyncState,
    PermissionSyncStatus,
)
from onyx.db.models import (
    ConnectorCredentialPair,
    DocPermissionSyncAttempt,
    ExternalGroupPermissionSyncAttempt,
)
from onyx.db.permission_sync_attempt import get_sync_health_by_pair
from tests.external_dependency_unit.indexing_helpers import make_cc_pair

_HISTORY = 1000
_START = datetime(2026, 1, 1, tzinfo=timezone.utc)
# No other test syncs this source, so no committed row joins its shared history.
_SHARED_SOURCE = DocumentSource.WIKIPEDIA
_SHARED_SOURCES = {_SHARED_SOURCE}
_KINDS = [CCPairRunKind.DOC_PERMISSION_SYNC, CCPairRunKind.GROUP_SYNC]
_SYNC_MODELS = (DocPermissionSyncAttempt, ExternalGroupPermissionSyncAttempt)


@pytest.fixture
def cc_pairs(db_session: Session) -> list[ConnectorCredentialPair]:
    """Two pairs that sync groups on their own and two of a shared source. Each
    has a long history in which only the newest sync of the first of each two
    is an open failure. Not committed, so the session's rollback removes them."""
    pairs = [
        make_cc_pair(db_session, source, commit=False)
        for source in (
            DocumentSource.GOOGLE_DRIVE,
            DocumentSource.GOOGLE_DRIVE,
            _SHARED_SOURCE,
            _SHARED_SOURCE,
        )
    ]
    for position, pair in enumerate(pairs):
        pair.access_type = AccessType.SYNC
        pair.last_time_perm_sync = _START
        pair.last_time_external_group_sync = _START
        newest_fails = position % 2 == 0
        for model in _SYNC_MODELS:
            db_session.execute(
                insert(model),
                [
                    {
                        "connector_credential_pair_id": pair.id,
                        "status": (
                            PermissionSyncStatus.FAILED
                            if number % 100 == 0
                            or (newest_fails and number == _HISTORY - 1)
                            else PermissionSyncStatus.SUCCESS
                        ),
                        # The first pair of a source syncs last.
                        "time_created": _START
                        + timedelta(minutes=5 * number, seconds=-position),
                    }
                    for number in range(_HISTORY)
                ],
            )
    db_session.flush()
    for model in _SYNC_MODELS:
        db_session.execute(text(f"ANALYZE {model.__tablename__}"))
    return pairs


def _history_rows_read(plan: dict[str, Any]) -> int:
    own = (
        (plan["Actual Rows"] + plan.get("Rows Removed by Filter", 0))
        * plan["Actual Loops"]
        if plan.get("Relation Name") in {model.__tablename__ for model in _SYNC_MODELS}
        else 0
    )
    return own + sum(_history_rows_read(child) for child in plan.get("Plans", []))


def _history_rows_read_by(db_session: Session, read: Callable[[], object]) -> int:
    statements: list[tuple[str, Any]] = []

    def capture(*args: Any) -> None:
        _, _, statement, parameters, _, _ = args
        statements.append((statement, parameters))

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", capture)
    try:
        read()
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    return sum(
        _history_rows_read(
            db_session.connection()
            .exec_driver_sql(
                f"EXPLAIN (ANALYZE, TIMING OFF, FORMAT JSON) {statement}", parameters
            )
            .scalar_one()[0]["Plan"]
        )
        for statement, parameters in statements
    )


def _open_filter(
    cc_pairs: list[ConnectorCredentialPair],
    status_groups: set[CCPairRunStatusGroup],
    errors: CCPairRunErrors | None,
) -> CCPairRunFilter:
    return CCPairRunFilter(
        cc_pair_ids=[pair.id for pair in cc_pairs],
        source=None,
        shared_sources=_SHARED_SOURCES,
        since=None,
        until=None,
        error_query=None,
        status_groups=status_groups,
        errors=errors,
        superseded=False,
        resolved=False,
    )


def test_sync_health_reads_only_the_newest_syncs(
    db_session: Session, cc_pairs: list[ConnectorCredentialPair]
) -> None:
    doc_states, group_states = get_sync_health_by_pair(
        db_session, cc_pairs, _SHARED_SOURCES
    )
    drive_failed, _, shared_failed, shared_sibling = (p.id for p in cc_pairs)
    failed = ConnectorSyncState.FAILED_TRANSIENT
    assert doc_states == {drive_failed: failed, shared_failed: failed}
    assert group_states == {
        drive_failed: failed,
        shared_failed: failed,
        shared_sibling: failed,
    }

    rows = _history_rows_read_by(
        db_session,
        lambda: get_sync_health_by_pair(db_session, cc_pairs, _SHARED_SOURCES),
    )
    assert rows < _HISTORY / 10


@pytest.mark.parametrize(
    "status_groups, errors, open_per_kind",
    [
        ({CCPairRunStatusGroup.FAILED}, None, 2),
        (
            {
                CCPairRunStatusGroup.RUNNING,
                CCPairRunStatusGroup.SUCCEEDED,
                CCPairRunStatusGroup.CANCELED,
            },
            CCPairRunErrors.UNRESOLVED,
            0,
        ),
    ],
)
def test_the_open_runs_are_read_without_the_history(
    db_session: Session,
    cc_pairs: list[ConnectorCredentialPair],
    status_groups: set[CCPairRunStatusGroup],
    errors: CCPairRunErrors | None,
    open_per_kind: int,
) -> None:
    run_filter = _open_filter(cc_pairs, status_groups, errors)

    def page() -> list[tuple[CCPairRunKind, int]]:
        return get_cc_pair_run_page(db_session, _KINDS, run_filter, 0, 20).order

    def count() -> int:
        return count_matching_runs(db_session, _KINDS, [run_filter])

    assert len(page()) == count() == open_per_kind * len(_KINDS)
    for read in (page, count):
        assert _history_rows_read_by(db_session, read) < _HISTORY / 10
