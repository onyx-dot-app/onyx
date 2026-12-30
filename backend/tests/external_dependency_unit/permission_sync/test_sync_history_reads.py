"""A pair keeps every permission sync and group sync, so the admin pages that
poll the state of the syncs must not read more rows when the history grows. The
tests compare the reads before and after it grows, because other tests leave
syncs in the shared database and a query can read those too."""

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from sqlalchemy import case, event, func, insert, literal, or_, select, text
from sqlalchemy.orm import Session

from onyx.configs.constants import DocumentSource
from onyx.connectors.models import InputType
from onyx.db.cc_pair_runs import count_matching_runs, get_cc_pair_run_page
from onyx.db.cc_pair_runs_models import CCPairRunFilter
from onyx.db.enums import (
    AccessType,
    CCPairRunErrors,
    CCPairRunKind,
    CCPairRunStatusGroup,
    ConnectorCredentialPairStatus,
    ConnectorSyncState,
    PermissionSyncStatus,
)
from onyx.db.models import (
    Connector,
    ConnectorCredentialPair,
    DocPermissionSyncAttempt,
    ExternalGroupPermissionSyncAttempt,
)
from onyx.db.permission_sync_attempt import get_sync_health_by_pair
from tests.external_dependency_unit.indexing_helpers import make_cc_pair

_SHORT_HISTORY = 100
_LONG_HISTORY = 5100
_QUIET_PAIRS = 500
_QUIET_HISTORY = 4
_NEWEST = datetime(2026, 1, 1, tzinfo=timezone.utc)
# No other test syncs this source, so no committed row joins its shared history.
_SHARED_SOURCE = DocumentSource.WIKIPEDIA
_SHARED_SOURCES = {_SHARED_SOURCE}
_KINDS = [CCPairRunKind.DOC_PERMISSION_SYNC, CCPairRunKind.GROUP_SYNC]
_SYNC_MODELS = (DocPermissionSyncAttempt, ExternalGroupPermissionSyncAttempt)


def _add_history(
    db_session: Session, cc_pairs: list[ConnectorCredentialPair], ages: range
) -> None:
    """A sync of each kind for each pair and age, where age 0 is the newest. The
    newest one failed for the first pair of each source, and so did a few old
    ones of each pair."""
    age = func.generate_series(ages.start, ages.stop - 1).column_valued("age")
    for position, pair in enumerate(cc_pairs):
        failed = age % 100 == 99
        if position % 2 == 0:
            failed = or_(failed, age == 0)
        for model in _SYNC_MODELS:
            db_session.execute(
                insert(model).from_select(
                    ["connector_credential_pair_id", "status", "time_created"],
                    select(
                        literal(pair.id),
                        case(
                            (failed, PermissionSyncStatus.FAILED.name),
                            else_=PermissionSyncStatus.SUCCESS.name,
                        ),
                        # The first pair of a source syncs last.
                        literal(_NEWEST - timedelta(seconds=position))
                        - age * timedelta(minutes=5),
                    ),
                )
            )
    for model in _SYNC_MODELS:
        db_session.execute(text(f"ANALYZE {model.__tablename__}"))


def _add_quiet_pairs(db_session: Session) -> None:
    """Many pairs with a few canceled syncs. Postgres then expects each pair to
    have a short history, and that there are many canceled syncs. So it finds the
    canceled syncs of a pair through the history of the pair, and reads all of a
    long history if the query gives the index no time to start at."""
    quiet = make_cc_pair(db_session, commit=False)
    connector_ids = db_session.scalars(
        insert(Connector).returning(Connector.id),
        [
            {
                "name": "quiet connector",
                "source": DocumentSource.MOCK_CONNECTOR,
                "input_type": InputType.POLL,
                "connector_specific_config": {},
            }
            for _ in range(_QUIET_PAIRS)
        ],
    ).all()
    pair_ids = db_session.scalars(
        insert(ConnectorCredentialPair).returning(ConnectorCredentialPair.id),
        [
            {
                "connector_id": connector_id,
                "credential_id": quiet.credential_id,
                "name": "quiet pair",
                "status": ConnectorCredentialPairStatus.ACTIVE,
                "access_type": AccessType.SYNC,
            }
            for connector_id in connector_ids
        ],
    ).all()
    for model in _SYNC_MODELS:
        db_session.execute(
            insert(model),
            [
                {
                    "connector_credential_pair_id": pair_id,
                    "status": PermissionSyncStatus.CANCELED,
                    "time_created": _NEWEST - timedelta(days=age),
                }
                for pair_id in pair_ids
                for age in range(_QUIET_HISTORY)
            ],
        )


@pytest.fixture
def cc_pairs(db_session: Session) -> list[ConnectorCredentialPair]:
    """Two pairs that sync groups on their own and two of a shared source, with
    a short history, among many quiet pairs. Not committed, so the session's rollback removes them."""
    pairs = [
        make_cc_pair(db_session, source, commit=False)
        for source in (
            DocumentSource.GOOGLE_DRIVE,
            DocumentSource.GOOGLE_DRIVE,
            _SHARED_SOURCE,
            _SHARED_SOURCE,
        )
    ]
    for pair in pairs:
        pair.access_type = AccessType.SYNC
        pair.last_time_perm_sync = _NEWEST
        pair.last_time_external_group_sync = _NEWEST
    db_session.flush()
    _add_quiet_pairs(db_session)
    _add_history(db_session, pairs, range(_SHORT_HISTORY))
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


def _assert_reads_do_not_grow_with_the_history(
    db_session: Session,
    cc_pairs: list[ConnectorCredentialPair],
    reads: list[Callable[[], object]],
) -> None:
    results = [read() for read in reads]
    before = [_history_rows_read_by(db_session, read) for read in reads]
    _add_history(db_session, cc_pairs, range(_SHORT_HISTORY, _LONG_HISTORY))
    after = [_history_rows_read_by(db_session, read) for read in reads]

    # A plan may read the old failures and, up to two times, the canceled syncs of
    # the quiet pairs. That is far less than one read of the history of a kind.
    added_per_kind = (_LONG_HISTORY - _SHORT_HISTORY) * len(cc_pairs)
    for rows_before, rows_after in zip(before, after, strict=True):
        assert rows_after - rows_before < added_per_kind / 2
    assert [read() for read in reads] == results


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

    _assert_reads_do_not_grow_with_the_history(
        db_session,
        cc_pairs,
        [lambda: get_sync_health_by_pair(db_session, cc_pairs, _SHARED_SOURCES)],
    )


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
    _assert_reads_do_not_grow_with_the_history(db_session, cc_pairs, [page, count])
