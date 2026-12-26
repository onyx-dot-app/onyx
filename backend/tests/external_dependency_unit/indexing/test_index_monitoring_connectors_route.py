"""Coverage for the indexing status page's connector list: buckets, rank sort,
search, filter and queue place, per-source counts across pages, the row's shared
groups, and the row's open error count, whole entities included."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from onyx.configs.constants import DocumentSource
from onyx.connectors.capability_checks.indexing_hold_models import IndexingHoldReason
from onyx.connectors.models import InputType
from onyx.db.cc_pair_run_resolution import resolve_runs__no_commit
from onyx.db.enums import (
    AccessType,
    CapabilityCheckRunStatus,
    CapabilityCheckTrigger,
    CapabilityReportRunStatus,
    CCPairRunKind,
    ConnectorCredentialPairStatus,
    ConnectorManageRole,
    ConnectorSyncState,
    IndexingStatus,
    PermissionSyncStatus,
    SyncStatus,
    SyncType,
)
from onyx.db.models import (
    CapabilityCheckRun,
    Connector,
    ConnectorCredentialPair,
    Credential,
    CredentialCapabilityReportRow,
    DocPermissionSyncAttempt,
    ExternalGroupPermissionSyncAttempt,
    IndexAttempt,
    IndexAttemptError,
    SyncRecord,
    User,
    User__UserGroup,
    UserGroup,
    UserGroup__CCPairDataAccess,
    UserGroup__ConnectorCredentialPair,
)
from onyx.db.permission_sync_attempt import get_sync_health_by_pair
from onyx.db.search_settings import get_current_search_settings
from onyx.server.documents import index_monitoring
from onyx.server.documents.index_monitoring import get_indexing_connectors
from onyx.server.documents.models import (
    IndexingConnectorRow,
    IndexingConnectorsResponse,
    IndexingConnectorStatus,
)
from tests.external_dependency_unit.conftest import create_test_user


def _prefix() -> str:
    """Earlier runs of these tests leave pairs behind, so each test names its
    pairs with its own prefix and searches the route by it."""
    return f"Monitor List {uuid4().hex[:8]}"


def _create_cc_pair(
    db_session: Session,
    prefix: str,
    name: str,
    status: ConnectorCredentialPairStatus = ConnectorCredentialPairStatus.ACTIVE,
    in_repeated_error_state: bool = False,
    source: DocumentSource = DocumentSource.GOOGLE_DRIVE,
    access_type: AccessType = AccessType.PUBLIC,
) -> ConnectorCredentialPair:
    owner = create_test_user(db_session, "monitor_list_owner")
    owner.personal_name = "Monitor List Owner"
    connector = Connector(
        name=f"{prefix} Connector",
        source=source,
        input_type=InputType.POLL,
        connector_specific_config={},
        refresh_freq=None,
        prune_freq=None,
    )
    db_session.add(connector)
    db_session.flush()
    credential = Credential(credential_json={}, user_id=owner.id, admin_public=True)
    db_session.add(credential)
    db_session.flush()
    cc_pair = ConnectorCredentialPair(
        connector_id=connector.id,
        credential_id=credential.id,
        name=f"{prefix} {name}",
        status=status,
        access_type=access_type,
        in_repeated_error_state=in_repeated_error_state,
        creator_id=owner.id,
    )
    db_session.add(cc_pair)
    db_session.commit()
    return cc_pair


def _index_attempt(
    db_session: Session,
    cc_pair: ConnectorCredentialPair,
    status: IndexingStatus,
    created: datetime,
    dispatched: bool = True,
    is_backfill: bool = False,
) -> IndexAttempt:
    queued = status == IndexingStatus.NOT_STARTED
    attempt = IndexAttempt(
        connector_credential_pair_id=cc_pair.id,
        search_settings_id=get_current_search_settings(db_session).id,
        from_beginning=False,
        is_backfill=is_backfill,
        status=status,
        time_started=(None if queued else created),
        # A queued attempt joins the line only once its task is sent.
        celery_task_id=(f"task-{uuid4().hex}" if queued and dispatched else None),
    )
    db_session.add(attempt)
    db_session.flush()
    attempt.time_created = created
    db_session.commit()
    return attempt


def _open_error(
    db_session: Session, cc_pair: ConnectorCredentialPair, attempt: IndexAttempt
) -> None:
    db_session.add(
        IndexAttemptError(
            index_attempt_id=attempt.id,
            connector_credential_pair_id=cc_pair.id,
            document_id=f"doc-{uuid4().hex[:8]}",
            failure_message="document unreadable",
            is_resolved=False,
        )
    )
    db_session.commit()


def _doc_permission_sync(
    db_session: Session,
    cc_pair: ConnectorCredentialPair,
    status: PermissionSyncStatus = PermissionSyncStatus.IN_PROGRESS,
) -> None:
    db_session.add(
        DocPermissionSyncAttempt(
            connector_credential_pair_id=cc_pair.id,
            status=status,
            time_started=datetime.now(timezone.utc),
        )
    )
    db_session.commit()


def _group_sync(
    db_session: Session,
    cc_pair: ConnectorCredentialPair,
    status: PermissionSyncStatus = PermissionSyncStatus.IN_PROGRESS,
) -> None:
    db_session.add(
        ExternalGroupPermissionSyncAttempt(
            connector_credential_pair_id=cc_pair.id,
            status=status,
            time_started=datetime.now(timezone.utc),
        )
    )
    db_session.commit()


def _share_with_groups(
    db_session: Session, cc_pair: ConnectorCredentialPair, names: list[str]
) -> None:
    """Shares the pair with new groups the way pair creation does for a private
    pair: each group manages the pair, and reads its documents when the access
    type takes data-access groups."""
    for name in names:
        group = UserGroup(name=name)
        db_session.add(group)
        db_session.flush()
        db_session.add(
            UserGroup__ConnectorCredentialPair(
                user_group_id=group.id,
                cc_pair_id=cc_pair.id,
                role=ConnectorManageRole.OPERATOR,
            )
        )
        if cc_pair.access_type in AccessType.data_access_types():
            db_session.add(
                UserGroup__CCPairDataAccess(
                    user_group_id=group.id,
                    cc_pair_id=cc_pair.id,
                    access_type=cc_pair.access_type,
                )
            )
    db_session.commit()


def _prune(
    db_session: Session,
    cc_pair: ConnectorCredentialPair,
    status: SyncStatus,
    started: datetime,
    num_docs_failed: int = 0,
) -> SyncRecord:
    record = SyncRecord(
        entity_id=cc_pair.id,
        sync_type=SyncType.PRUNING,
        sync_status=status,
        num_docs_synced=0,
        num_docs_failed=num_docs_failed,
        sync_start_time=started,
        sync_end_time=started + timedelta(minutes=1),
    )
    db_session.add(record)
    db_session.commit()
    return record


def _failed_check(
    db_session: Session, cc_pair: ConnectorCredentialPair
) -> CapabilityCheckRun:
    run = CapabilityCheckRun(
        credential_id=cc_pair.credential_id,
        connector_id=cc_pair.connector_id,
        run_id=uuid4(),
        trigger=CapabilityCheckTrigger.SCHEDULED,
        status=CapabilityCheckRunStatus.FAILED_TO_RUN,
    )
    db_session.add(run)
    db_session.commit()
    return run


def _connectors(
    db_session: Session,
    q: str,
    status: list[IndexingConnectorStatus] | None = None,
    page_num: int = 0,
    page_size: int = 20,
) -> IndexingConnectorsResponse:
    admin = create_test_user(db_session, "monitor_list_admin", is_admin=True)
    return get_indexing_connectors(
        page_num=page_num,
        page_size=page_size,
        q=q,
        status=status,
        user=admin,
        db_session=db_session,
    )


def test_pairs_sort_by_rank_then_name_and_open_errors_take_rank_three(
    db_session: Session,
) -> None:
    now = datetime.now(timezone.utc)
    prefix = _prefix()
    # Active indexing takes rank 1; permission sync keeps an active pair Indexed.
    indexing = _create_cc_pair(db_session, prefix, "b indexing")
    syncing = _create_cc_pair(
        db_session, prefix, "a syncing", access_type=AccessType.SYNC
    )
    failed = _create_cc_pair(db_session, prefix, "failed", in_repeated_error_state=True)
    # Open errors outrank the name: "y" sorts after every other name.
    errors = _create_cc_pair(db_session, prefix, "y errors")
    deleting = _create_cc_pair(
        db_session, prefix, "deleting", ConnectorCredentialPairStatus.DELETING
    )
    scheduled = _create_cc_pair(
        db_session, prefix, "scheduled", ConnectorCredentialPairStatus.SCHEDULED
    )
    indexed_b = _create_cc_pair(db_session, prefix, "b indexed")
    # Case-insensitive: "C" sorts after "b". The source plays no part.
    indexed_c = _create_cc_pair(db_session, prefix, "C indexed")
    indexed_z = _create_cc_pair(
        db_session, prefix, "z indexed", source=DocumentSource.CONFLUENCE
    )
    paused = _create_cc_pair(
        db_session, prefix, "paused", ConnectorCredentialPairStatus.PAUSED
    )
    running = _index_attempt(db_session, indexing, IndexingStatus.IN_PROGRESS, now)
    # A running pair with open errors keeps rank 1.
    _open_error(db_session, indexing, running)
    _index_attempt(db_session, syncing, IndexingStatus.SUCCESS, now)
    _doc_permission_sync(db_session, syncing)
    failed_attempt = _index_attempt(db_session, failed, IndexingStatus.SUCCESS, now)
    # A failed pair with open errors keeps rank 2.
    _open_error(db_session, failed, failed_attempt)
    errored = _index_attempt(
        db_session, errors, IndexingStatus.COMPLETED_WITH_ERRORS, now
    )
    _open_error(db_session, errors, errored)
    for cc_pair in (indexed_b, indexed_c, indexed_z, paused):
        _index_attempt(db_session, cc_pair, IndexingStatus.SUCCESS, now)

    response = _connectors(db_session, prefix)

    expected = [
        indexing.name,
        failed.name,
        errors.name,
        deleting.name,
        scheduled.name,
        syncing.name,
        indexed_b.name,
        indexed_c.name,
        indexed_z.name,
        paused.name,
    ]
    assert [row.name for row in response.items] == expected
    by_name = {row.name: row for row in response.items}
    assert by_name[errors.name].status == IndexingConnectorStatus.INDEXED
    assert by_name[errors.name].open_error_count == 1
    assert by_name[syncing.name].status == IndexingConnectorStatus.INDEXED
    assert by_name[syncing.name].permission_sync_state == ConnectorSyncState.SYNCING
    assert response.total_items == len(expected)
    assert response.status_counts == {
        IndexingConnectorStatus.INDEXING: 1,
        IndexingConnectorStatus.FAILED: 1,
        IndexingConnectorStatus.DELETING: 1,
        IndexingConnectorStatus.SCHEDULED: 1,
        IndexingConnectorStatus.INDEXED: 5,
        IndexingConnectorStatus.PAUSED: 1,
    }
    assert by_name[indexed_b.name].creator_name == "Monitor List Owner"
    assert by_name[indexed_b.name].permissions["operate"] is True

    # The open-errors rank holds across page boundaries, not only within a page.
    paged = [
        row.name
        for page_num in range(4)
        for row in _connectors(db_session, prefix, page_num=page_num, page_size=3).items
    ]
    assert paged == expected

    filtered = _connectors(db_session, prefix, status=[IndexingConnectorStatus.INDEXED])

    assert [row.name for row in filtered.items] == [
        errors.name,
        syncing.name,
        indexed_b.name,
        indexed_c.name,
        indexed_z.name,
    ]
    assert filtered.total_items == 5
    assert filtered.status_counts == response.status_counts


def test_a_deleting_pair_has_its_own_bucket_and_an_invalid_one_reads_failed(
    db_session: Session,
) -> None:
    now = datetime.now(timezone.utc)
    prefix = _prefix()
    deleting = _create_cc_pair(
        db_session, prefix, "deleting", ConnectorCredentialPairStatus.DELETING
    )
    invalid = _create_cc_pair(
        db_session, prefix, "invalid", ConnectorCredentialPairStatus.INVALID
    )
    _index_attempt(db_session, deleting, IndexingStatus.FAILED, now)

    response = _connectors(db_session, prefix)

    statuses = {row.name: row.status for row in response.items}
    assert statuses == {
        deleting.name: IndexingConnectorStatus.DELETING,
        invalid.name: IndexingConnectorStatus.FAILED,
    }
    assert response.status_counts[IndexingConnectorStatus.DELETING] == 1
    assert response.status_counts[IndexingConnectorStatus.FAILED] == 1

    filtered = _connectors(
        db_session, prefix, status=[IndexingConnectorStatus.DELETING]
    )

    assert [row.name for row in filtered.items] == [deleting.name]
    assert filtered.status_counts == response.status_counts


def test_a_running_backfill_is_the_pairs_current_run(db_session: Session) -> None:
    now = datetime.now(timezone.utc)
    prefix = _prefix()
    cc_pair = _create_cc_pair(db_session, prefix, "backfilling")
    _index_attempt(
        db_session, cc_pair, IndexingStatus.SUCCESS, now - timedelta(hours=1)
    )
    backfill = _index_attempt(
        db_session, cc_pair, IndexingStatus.IN_PROGRESS, now, is_backfill=True
    )

    response = _connectors(db_session, prefix)

    row = response.items[0]
    assert row.status == IndexingConnectorStatus.INDEXING
    assert row.latest_index_attempt is not None
    assert row.latest_index_attempt.id == backfill.id


def test_search_narrows_the_counts_and_pages_hold_their_order(
    db_session: Session,
) -> None:
    now = datetime.now(timezone.utc)
    prefix = _prefix()
    names = ["page c", "page a", "page b"]
    for name in names:
        pair = _create_cc_pair(db_session, prefix, name)
        _index_attempt(db_session, pair, IndexingStatus.SUCCESS, now)
    _create_cc_pair(db_session, prefix, "other")

    first = _connectors(db_session, f"{prefix} page", page_size=2)
    second = _connectors(db_session, f"{prefix} page", page_num=1, page_size=2)

    assert [row.name for row in first.items] == [
        f"{prefix} page a",
        f"{prefix} page b",
    ]
    assert [row.name for row in second.items] == [f"{prefix} page c"]
    assert first.total_items == 3
    assert first.status_counts[IndexingConnectorStatus.INDEXED] == 3
    assert first.status_counts[IndexingConnectorStatus.SCHEDULED] == 0


def test_a_queued_attempt_knows_its_place_in_line(db_session: Session) -> None:
    now = datetime.now(timezone.utc)
    prefix = _prefix()
    second = _create_cc_pair(
        db_session, prefix, "queued second", ConnectorCredentialPairStatus.SCHEDULED
    )
    first = _create_cc_pair(
        db_session, prefix, "queued first", ConnectorCredentialPairStatus.SCHEDULED
    )
    held = _create_cc_pair(
        db_session, prefix, "queued held", ConnectorCredentialPairStatus.SCHEDULED
    )
    _index_attempt(db_session, first, IndexingStatus.NOT_STARTED, now)
    _index_attempt(
        db_session, second, IndexingStatus.NOT_STARTED, now + timedelta(seconds=1)
    )
    _index_attempt(db_session, held, IndexingStatus.NOT_STARTED, now, dispatched=False)

    response = _connectors(
        db_session, prefix, status=[IndexingConnectorStatus.SCHEDULED]
    )

    positions = {row.name: row.queue_position for row in response.items}
    assert positions[held.name] is None
    first_position = positions[first.name]
    second_position = positions[second.name]
    assert first_position is not None
    assert second_position is not None
    # Other pairs may be queued ahead, so only the order between these two holds.
    assert first_position < second_position


def test_a_rows_open_error_count_includes_whole_entity_failures(
    db_session: Session,
) -> None:
    now = datetime.now(timezone.utc)
    prefix = _prefix()
    entity_only = _create_cc_pair(db_session, prefix, "a entity only")
    resolved = _create_cc_pair(db_session, prefix, "b resolved")
    for cc_pair in (entity_only, resolved):
        attempt = _index_attempt(
            db_session, cc_pair, IndexingStatus.COMPLETED_WITH_ERRORS, now
        )
        # A whole mailbox failed, so the error names no document.
        db_session.add(
            IndexAttemptError(
                index_attempt_id=attempt.id,
                connector_credential_pair_id=cc_pair.id,
                entity_id="mailbox-1",
                failure_message="mailbox unreadable",
                is_resolved=False,
            )
        )
        db_session.commit()
    resolve_runs__no_commit(
        db_session, {(CCPairRunKind.INDEXING, attempt.id): resolved.id}, None
    )
    db_session.commit()

    rows = {row.name: row for row in _connectors(db_session, prefix).items}

    assert rows[entity_only.name].open_error_count == 1
    latest = rows[entity_only.name].latest_index_attempt
    assert latest is not None
    assert latest.open_doc_error_count == 0
    assert rows[resolved.name].open_error_count == 0


def test_a_running_permission_or_group_sync_reports_sync_state_without_stealing_status(
    db_session: Session,
) -> None:
    now = datetime.now(timezone.utc)
    prefix = _prefix()
    doc_sync = _create_cc_pair(
        db_session, prefix, "doc sync", access_type=AccessType.SYNC
    )
    group_sync = _create_cc_pair(
        db_session, prefix, "group sync", access_type=AccessType.SYNC
    )
    both = _create_cc_pair(
        db_session, prefix, "index and sync", access_type=AccessType.SYNC
    )
    finished = _create_cc_pair(
        db_session, prefix, "sync finished", access_type=AccessType.SYNC
    )
    for cc_pair in (doc_sync, group_sync, finished):
        _index_attempt(db_session, cc_pair, IndexingStatus.SUCCESS, now)
    _index_attempt(db_session, both, IndexingStatus.IN_PROGRESS, now)
    _doc_permission_sync(db_session, doc_sync)
    _group_sync(db_session, group_sync)
    _doc_permission_sync(db_session, both)
    _group_sync(db_session, both)
    # Only a sync that runs now counts.
    _doc_permission_sync(db_session, finished, PermissionSyncStatus.SUCCESS)
    _group_sync(db_session, finished, PermissionSyncStatus.SUCCESS)

    response = _connectors(db_session, prefix)

    rows = {row.name: row for row in response.items}
    assert {name: row.status for name, row in rows.items()} == {
        doc_sync.name: IndexingConnectorStatus.INDEXED,
        group_sync.name: IndexingConnectorStatus.INDEXED,
        both.name: IndexingConnectorStatus.INDEXING,
        finished.name: IndexingConnectorStatus.INDEXED,
    }
    assert rows[doc_sync.name].permission_sync_state == ConnectorSyncState.SYNCING
    assert rows[doc_sync.name].group_sync_state is None
    assert rows[group_sync.name].group_sync_state == ConnectorSyncState.SYNCING
    assert rows[group_sync.name].permission_sync_state is None
    assert rows[both.name].permission_sync_state == ConnectorSyncState.SYNCING
    assert rows[both.name].group_sync_state == ConnectorSyncState.SYNCING
    assert rows[finished.name].permission_sync_state is None
    assert rows[finished.name].group_sync_state is None
    assert response.status_counts[IndexingConnectorStatus.INDEXING] == 1
    assert response.status_counts[IndexingConnectorStatus.INDEXED] == 3


def test_source_counts_hold_the_full_counts_on_every_page(
    db_session: Session,
) -> None:
    now = datetime.now(timezone.utc)
    prefix = _prefix()
    gmail_a = _create_cc_pair(
        db_session, prefix, "a gmail", source=DocumentSource.GMAIL
    )
    gmail_b = _create_cc_pair(
        db_session, prefix, "b gmail", source=DocumentSource.GMAIL
    )
    drive = _create_cc_pair(db_session, prefix, "c drive")
    gmail_paused = _create_cc_pair(
        db_session,
        prefix,
        "d gmail paused",
        ConnectorCredentialPairStatus.PAUSED,
        source=DocumentSource.GMAIL,
    )
    for cc_pair in (gmail_a, gmail_b, drive, gmail_paused):
        _index_attempt(db_session, cc_pair, IndexingStatus.SUCCESS, now)

    pages = [
        _connectors(db_session, prefix, page_num=page_num, page_size=1)
        for page_num in range(4)
    ]

    assert [page.items[0].name for page in pages] == [
        gmail_a.name,
        gmail_b.name,
        drive.name,
        gmail_paused.name,
    ]
    for page in pages:
        assert page.source_counts == {
            DocumentSource.GMAIL: 3,
            DocumentSource.GOOGLE_DRIVE: 1,
        }

    indexed = _connectors(
        db_session, prefix, status=[IndexingConnectorStatus.INDEXED], page_size=1
    )
    assert indexed.source_counts == {
        DocumentSource.GMAIL: 2,
        DocumentSource.GOOGLE_DRIVE: 1,
    }
    searched = _connectors(db_session, f"{prefix} c drive")
    assert searched.source_counts == {DocumentSource.GOOGLE_DRIVE: 1}


def test_no_matching_pairs_gives_empty_counts(db_session: Session) -> None:
    response = _connectors(db_session, _prefix())

    assert response.items == []
    assert response.source_counts == {}
    assert response.status_counts == dict.fromkeys(IndexingConnectorStatus, 0)


def test_a_private_row_names_its_shared_groups(db_session: Session) -> None:
    prefix = _prefix()
    private = _create_cc_pair(
        db_session, prefix, "private", access_type=AccessType.PRIVATE
    )
    public = _create_cc_pair(db_session, prefix, "public")
    synced = _create_cc_pair(db_session, prefix, "synced", access_type=AccessType.SYNC)
    group_names = [f"{prefix} group {index}" for index in range(3)]
    _share_with_groups(db_session, private, group_names)
    # Groups that manage a public or synced pair do not make it shared.
    _share_with_groups(db_session, public, [f"{prefix} public managers"])
    _share_with_groups(db_session, synced, [f"{prefix} synced managers"])

    rows = {row.name: row for row in _connectors(db_session, prefix).items}

    assert rows[private.name].group_count == 3
    assert sorted(rows[private.name].group_names) == sorted(group_names)
    for name in (public.name, synced.name):
        assert rows[name].group_count == 0
        assert rows[name].group_names == []


def test_a_scoped_reader_counts_only_readable_pairs(db_session: Session) -> None:
    now = datetime.now(timezone.utc)
    prefix = _prefix()
    reader = create_test_user(db_session, "monitor_list_reader")
    readable_paused = _create_cc_pair(
        db_session, prefix, "readable paused", ConnectorCredentialPairStatus.PAUSED
    )
    readable_gmail = _create_cc_pair(
        db_session, prefix, "readable gmail", source=DocumentSource.GMAIL
    )
    # Private with no group the reader belongs to, so the reader cannot read it.
    hidden_paused = _create_cc_pair(
        db_session,
        prefix,
        "hidden paused",
        ConnectorCredentialPairStatus.PAUSED,
        source=DocumentSource.GMAIL,
        access_type=AccessType.PRIVATE,
    )
    hidden_syncing = _create_cc_pair(
        db_session, prefix, "hidden syncing", access_type=AccessType.PRIVATE
    )
    for cc_pair in (readable_paused, readable_gmail, hidden_paused, hidden_syncing):
        _index_attempt(db_session, cc_pair, IndexingStatus.SUCCESS, now)
    _doc_permission_sync(db_session, hidden_syncing)

    response = get_indexing_connectors(
        page_num=0,
        page_size=20,
        q=prefix,
        status=None,
        user=reader,
        db_session=db_session,
    )

    assert {row.name for row in response.items} == {
        readable_paused.name,
        readable_gmail.name,
    }
    assert response.status_counts[IndexingConnectorStatus.PAUSED] == 1
    assert response.status_counts[IndexingConnectorStatus.INDEXED] == 1
    assert sum(response.status_counts.values()) == 2
    assert response.source_counts == {
        DocumentSource.GOOGLE_DRIVE: 1,
        DocumentSource.GMAIL: 1,
    }


def test_the_indexing_filter_returns_only_indexing_rows_and_keeps_every_count(
    db_session: Session,
) -> None:
    now = datetime.now(timezone.utc)
    prefix = _prefix()
    indexing = _create_cc_pair(db_session, prefix, "indexing")
    indexed = _create_cc_pair(db_session, prefix, "indexed")
    paused = _create_cc_pair(
        db_session, prefix, "paused", ConnectorCredentialPairStatus.PAUSED
    )
    _index_attempt(db_session, indexing, IndexingStatus.IN_PROGRESS, now)
    for cc_pair in (indexed, paused):
        _index_attempt(db_session, cc_pair, IndexingStatus.SUCCESS, now)

    unfiltered = _connectors(db_session, prefix)
    filtered = _connectors(
        db_session, prefix, status=[IndexingConnectorStatus.INDEXING]
    )

    assert [row.name for row in filtered.items] == [indexing.name]
    assert filtered.total_items == 1
    assert filtered.status_counts == unfiltered.status_counts
    assert filtered.status_counts[IndexingConnectorStatus.INDEXING] == 1
    assert filtered.status_counts[IndexingConnectorStatus.INDEXED] == 1
    assert filtered.status_counts[IndexingConnectorStatus.PAUSED] == 1


def test_the_running_filter_returns_indexing_rows_while_syncing_stays_indexed(
    db_session: Session,
) -> None:
    now = datetime.now(timezone.utc)
    prefix = _prefix()
    indexing = _create_cc_pair(db_session, prefix, "b indexing")
    syncing = _create_cc_pair(
        db_session, prefix, "a syncing", access_type=AccessType.SYNC
    )
    indexed = _create_cc_pair(db_session, prefix, "c indexed")
    _index_attempt(db_session, indexing, IndexingStatus.IN_PROGRESS, now)
    for cc_pair in (syncing, indexed):
        _index_attempt(db_session, cc_pair, IndexingStatus.SUCCESS, now)
    _group_sync(db_session, syncing)

    running = _connectors(
        db_session,
        prefix,
        status=[IndexingConnectorStatus.INDEXING],
    )

    assert [row.name for row in running.items] == [indexing.name]
    assert running.total_items == 1
    assert running.status_counts[IndexingConnectorStatus.INDEXED] == 2


def test_a_failed_prune_or_check_ranks_a_connector_third(
    db_session: Session,
) -> None:
    now = datetime.now(timezone.utc)
    prefix = _prefix()
    running = _create_cc_pair(db_session, prefix, "b running")
    prune_failed = _create_cc_pair(db_session, prefix, "z prune failed")
    check_failed = _create_cc_pair(db_session, prefix, "y check failed")
    indexed = _create_cc_pair(db_session, prefix, "a indexed")
    prune_fixed = _create_cc_pair(db_session, prefix, "x prune fixed")
    check_resolved = _create_cc_pair(db_session, prefix, "w check resolved")
    _index_attempt(db_session, running, IndexingStatus.IN_PROGRESS, now)
    for cc_pair in (prune_failed, check_failed, indexed, prune_fixed, check_resolved):
        _index_attempt(db_session, cc_pair, IndexingStatus.SUCCESS, now)
    # A running pair with a failed prune keeps rank 1.
    _prune(db_session, running, SyncStatus.FAILED, now)
    _prune(db_session, prune_failed, SyncStatus.FAILED, now)
    _failed_check(db_session, check_failed)
    _prune(db_session, prune_fixed, SyncStatus.FAILED, now - timedelta(hours=2))
    _prune(db_session, prune_fixed, SyncStatus.SUCCESS, now - timedelta(hours=1))
    resolved_check = _failed_check(db_session, check_resolved)
    resolve_runs__no_commit(
        db_session, {(CCPairRunKind.CHECKS, resolved_check.id): check_resolved.id}, None
    )
    db_session.commit()

    response = _connectors(db_session, prefix)

    assert [row.name for row in response.items] == [
        running.name,
        check_failed.name,
        prune_failed.name,
        indexed.name,
        check_resolved.name,
        prune_fixed.name,
    ]
    rows = {row.name: row for row in response.items}
    # Pruning and checks never set the state.
    assert rows[prune_failed.name].status == IndexingConnectorStatus.INDEXED
    assert rows[check_failed.name].status == IndexingConnectorStatus.INDEXED
    assert rows[running.name].status == IndexingConnectorStatus.INDEXING
    open_counts = {name: row.open_error_count for name, row in rows.items()}
    assert open_counts == {
        running.name: 1,
        check_failed.name: 1,
        prune_failed.name: 1,
        indexed.name: 0,
        check_resolved.name: 0,
        prune_fixed.name: 0,
    }


def test_a_prune_that_could_not_remove_documents_ranks_a_connector_third(
    db_session: Session,
) -> None:
    now = datetime.now(timezone.utc)
    prefix = _prefix()
    open_items = _create_cc_pair(db_session, prefix, "z prune items open")
    indexed = _create_cc_pair(db_session, prefix, "a indexed")
    superseded = _create_cc_pair(db_session, prefix, "x prune items superseded")
    resolved = _create_cc_pair(db_session, prefix, "y prune items resolved")
    for cc_pair in (open_items, indexed, superseded, resolved):
        _index_attempt(db_session, cc_pair, IndexingStatus.SUCCESS, now)
    _prune(db_session, open_items, SyncStatus.SUCCESS, now, num_docs_failed=2)
    _prune(
        db_session,
        superseded,
        SyncStatus.SUCCESS,
        now - timedelta(hours=2),
        num_docs_failed=2,
    )
    _prune(db_session, superseded, SyncStatus.SUCCESS, now - timedelta(hours=1))
    resolved_prune = _prune(
        db_session, resolved, SyncStatus.SUCCESS, now, num_docs_failed=2
    )
    resolve_runs__no_commit(
        db_session, {(CCPairRunKind.PRUNING, resolved_prune.id): resolved.id}, None
    )
    db_session.commit()

    response = _connectors(db_session, prefix)

    assert [row.name for row in response.items] == [
        open_items.name,
        indexed.name,
        superseded.name,
        resolved.name,
    ]
    rows = {row.name: row for row in response.items}
    assert rows[open_items.name].status == IndexingConnectorStatus.INDEXED
    open_counts = {name: row.open_error_count for name, row in rows.items()}
    assert open_counts == {
        open_items.name: 1,
        indexed.name: 0,
        superseded.name: 0,
        resolved.name: 0,
    }


def test_a_scoped_reader_sees_only_the_shared_groups_they_can_see(
    db_session: Session,
) -> None:
    prefix = _prefix()
    private = _create_cc_pair(
        db_session, prefix, "private", access_type=AccessType.PRIVATE
    )
    restricted = _create_cc_pair(
        db_session, prefix, "restricted", access_type=AccessType.SYNC_RESTRICTED
    )
    group_names = [f"{prefix} group {index}" for index in range(3)]
    _share_with_groups(db_session, private, group_names)
    _share_with_groups(db_session, restricted, [f"{prefix} restricted group"])
    groups = {
        group.name: group
        for group in db_session.scalars(
            select(UserGroup).where(UserGroup.name.in_(group_names))
        )
    }
    manager = create_test_user(db_session, "monitor_list_manager")
    member = create_test_user(db_session, "monitor_list_member")
    for name in group_names[:2]:
        db_session.add(
            User__UserGroup(
                user_id=manager.id, user_group_id=groups[name].id, is_manager=True
            )
        )
    db_session.add(
        User__UserGroup(
            user_id=member.id, user_group_id=groups[group_names[2]].id, is_manager=False
        )
    )
    db_session.commit()
    db_session.refresh(manager)

    def private_row(user: User) -> IndexingConnectorRow:
        response = get_indexing_connectors(
            page_num=0,
            page_size=20,
            q=prefix,
            status=None,
            user=user,
            db_session=db_session,
        )
        return next(row for row in response.items if row.name == private.name)

    admin_rows = {row.name: row for row in _connectors(db_session, prefix).items}
    assert admin_rows[private.name].group_names == group_names
    assert admin_rows[restricted.name].group_names == [f"{prefix} restricted group"]
    managed = private_row(manager)
    assert managed.group_names == group_names[:2]
    assert managed.group_count == 2
    read_only = private_row(member)
    assert read_only.group_names == []
    assert read_only.group_count == 0


def test_a_running_shared_group_sync_propagates_group_sync_state_to_every_perm_pair(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The EE lookup is a noop in CE, so the test names the shared source itself.
    monkeypatch.setattr(
        index_monitoring,
        "shared_group_sync_sources",
        lambda: {DocumentSource.CONFLUENCE},
    )
    now = datetime.now(timezone.utc)
    prefix = _prefix()
    recorder = _create_cc_pair(
        db_session,
        prefix,
        "confluence a",
        source=DocumentSource.CONFLUENCE,
        access_type=AccessType.SYNC,
    )
    sibling = _create_cc_pair(
        db_session,
        prefix,
        "confluence b",
        source=DocumentSource.CONFLUENCE,
        access_type=AccessType.SYNC,
    )
    drive_recorder = _create_cc_pair(
        db_session, prefix, "drive a", access_type=AccessType.SYNC
    )
    drive_sibling = _create_cc_pair(
        db_session, prefix, "drive b", access_type=AccessType.SYNC
    )
    for cc_pair in (recorder, sibling, drive_recorder, drive_sibling):
        _index_attempt(db_session, cc_pair, IndexingStatus.SUCCESS, now)
    _group_sync(db_session, recorder)
    # A source whose group sync runs per pair marks only that pair.
    _group_sync(db_session, drive_recorder)

    try:
        rows = {row.name: row for row in _connectors(db_session, prefix).items}
    finally:
        db_session.rollback()
        db_session.execute(
            update(ExternalGroupPermissionSyncAttempt)
            .where(
                ExternalGroupPermissionSyncAttempt.connector_credential_pair_id
                == recorder.id
            )
            .values(status=PermissionSyncStatus.SUCCESS)
        )
        db_session.commit()

    assert {name: row.status for name, row in rows.items()} == {
        recorder.name: IndexingConnectorStatus.INDEXED,
        sibling.name: IndexingConnectorStatus.INDEXED,
        drive_recorder.name: IndexingConnectorStatus.INDEXED,
        drive_sibling.name: IndexingConnectorStatus.INDEXED,
    }
    assert {name: row.group_sync_state for name, row in rows.items()} == {
        recorder.name: ConnectorSyncState.SYNCING,
        sibling.name: ConnectorSyncState.SYNCING,
        drive_recorder.name: ConnectorSyncState.SYNCING,
        drive_sibling.name: None,
    }


def test_sync_health_streaks_shared_recovery_and_recipient_reset_cutoff(
    db_session: Session,
) -> None:
    now = datetime.now(timezone.utc)
    prefix = _prefix()
    transient_doc = _create_cc_pair(
        db_session, prefix, "transient doc", access_type=AccessType.SYNC
    )
    transient_doc.last_time_perm_sync = now - timedelta(hours=2)
    repeated_doc = _create_cc_pair(
        db_session, prefix, "repeated doc", access_type=AccessType.SYNC
    )
    repeated_doc.last_time_perm_sync = now - timedelta(hours=2)
    initial_doc = _create_cc_pair(
        db_session, prefix, "initial doc", access_type=AccessType.SYNC
    )

    conf_recorder = _create_cc_pair(
        db_session,
        prefix,
        "conf recorder",
        source=DocumentSource.CONFLUENCE,
        access_type=AccessType.SYNC,
    )
    conf_recorder.last_time_external_group_sync = now - timedelta(hours=2)
    conf_reset = _create_cc_pair(
        db_session,
        prefix,
        "conf reset",
        source=DocumentSource.CONFLUENCE,
        access_type=AccessType.SYNC,
    )
    conf_reset.perm_sync_pending_since = now - timedelta(minutes=5)
    db_session.commit()

    # Transient (1 failure after prior success) vs repeated (3 consecutive) vs initial (never synced).
    db_session.add(
        DocPermissionSyncAttempt(
            connector_credential_pair_id=transient_doc.id,
            status=PermissionSyncStatus.FAILED,
            time_created=now - timedelta(minutes=10),
        )
    )
    for offset in (30, 20, 10):
        db_session.add(
            DocPermissionSyncAttempt(
                connector_credential_pair_id=repeated_doc.id,
                status=PermissionSyncStatus.FAILED,
                time_created=now - timedelta(minutes=offset),
            )
        )
    db_session.add(
        DocPermissionSyncAttempt(
            connector_credential_pair_id=initial_doc.id,
            status=PermissionSyncStatus.FAILED,
            time_created=now - timedelta(minutes=10),
        )
    )
    # Pre-reset Confluence failures newer than any leftover rows from earlier tests.
    base = now + timedelta(minutes=10)
    conf_reset.perm_sync_pending_since = base + timedelta(minutes=35)
    db_session.commit()

    conf_attempt_ids: list[int] = []
    for offset in (10, 20, 30):
        attempt = ExternalGroupPermissionSyncAttempt(
            connector_credential_pair_id=conf_recorder.id,
            status=PermissionSyncStatus.FAILED,
            time_created=base + timedelta(minutes=offset),
        )
        db_session.add(attempt)
        db_session.flush()
        conf_attempt_ids.append(attempt.id)
    db_session.commit()

    try:
        pairs = [transient_doc, repeated_doc, initial_doc, conf_recorder, conf_reset]
        doc_states, group_states = get_sync_health_by_pair(
            db_session, pairs, {DocumentSource.CONFLUENCE}
        )
        assert doc_states[transient_doc.id] == ConnectorSyncState.FAILED_TRANSIENT
        assert doc_states[repeated_doc.id] == ConnectorSyncState.FAILED_ESCALATED
        assert doc_states[initial_doc.id] == ConnectorSyncState.FAILED_ESCALATED
        assert group_states[conf_recorder.id] == ConnectorSyncState.FAILED_ESCALATED
        assert conf_reset.id not in group_states

        # A newer SUCCESS on the sibling clears the shared source streak for both.
        recovery = ExternalGroupPermissionSyncAttempt(
            connector_credential_pair_id=conf_reset.id,
            status=PermissionSyncStatus.SUCCESS,
            time_created=base + timedelta(minutes=40),
        )
        db_session.add(recovery)
        db_session.flush()
        conf_attempt_ids.append(recovery.id)
        db_session.commit()
        _, recovered_group_states = get_sync_health_by_pair(
            db_session, pairs, {DocumentSource.CONFLUENCE}
        )
        assert conf_recorder.id not in recovered_group_states
        assert conf_reset.id not in recovered_group_states
    finally:
        db_session.rollback()
        db_session.query(ExternalGroupPermissionSyncAttempt).filter(
            ExternalGroupPermissionSyncAttempt.id.in_(conf_attempt_ids)
        ).delete(synchronize_session=False)
        db_session.commit()


def test_shared_group_sync_open_error_count_when_recorder_filtered_out(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        index_monitoring,
        "shared_group_sync_sources",
        lambda: {DocumentSource.CONFLUENCE},
    )
    now = datetime.now(timezone.utc)
    prefix = _prefix()
    recorder = _create_cc_pair(
        db_session,
        prefix,
        "recorder alpha",
        source=DocumentSource.CONFLUENCE,
        access_type=AccessType.SYNC,
    )
    sibling = _create_cc_pair(
        db_session,
        prefix,
        "sibling beta",
        source=DocumentSource.CONFLUENCE,
        access_type=AccessType.SYNC,
    )
    for cc_pair in (recorder, sibling):
        _index_attempt(db_session, cc_pair, IndexingStatus.SUCCESS, now)

    attempt = ExternalGroupPermissionSyncAttempt(
        connector_credential_pair_id=recorder.id,
        status=PermissionSyncStatus.FAILED,
        error_message="boom",
        time_created=now + timedelta(minutes=5),
        time_finished=now + timedelta(minutes=6),
    )
    db_session.add(attempt)
    db_session.commit()

    try:
        # Filter to sibling only so recorder is excluded from the route's filtered list.
        response = _connectors(db_session, f"{prefix} sibling beta")
        assert len(response.items) == 1
        assert response.items[0].cc_pair_id == sibling.id
        assert response.items[0].open_error_count >= 1
    finally:
        db_session.rollback()
        db_session.query(ExternalGroupPermissionSyncAttempt).filter(
            ExternalGroupPermissionSyncAttempt.id == attempt.id
        ).delete(synchronize_session=False)
        db_session.commit()


def test_held_first_run_with_persisted_waiting_attempt_reports_failed_hold_reason(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime.now(timezone.utc)
    prefix = _prefix()
    held = _create_cc_pair(
        db_session,
        prefix,
        "held first run",
        ConnectorCredentialPairStatus.SCHEDULED,
        source=DocumentSource.GOOGLE_DRIVE,
    )
    # Persisted waiting attempt with no celery_task_id — undispatched, so hold still applies.
    _index_attempt(db_session, held, IndexingStatus.NOT_STARTED, now, dispatched=False)
    db_session.add(
        CredentialCapabilityReportRow(
            credential_id=held.credential_id,
            connector_id=held.connector_id,
            source=DocumentSource.GOOGLE_DRIVE,
            trigger=CapabilityCheckTrigger.MANUAL,
            run_status=CapabilityReportRunStatus.FAILED_TO_RUN,
            run_started_at=now,
        )
    )
    db_session.commit()

    monkeypatch.setattr(
        "onyx.connectors.capability_checks.indexing_hold.CONNECTOR_CHECKS_ENABLED",
        True,
    )
    monkeypatch.setattr(
        "onyx.connectors.capability_checks.indexing_hold.has_named_capability_checks",
        lambda _source: True,
    )

    rows = {row.name: row for row in _connectors(db_session, prefix).items}
    assert rows[held.name].status == IndexingConnectorStatus.FAILED
    assert (
        rows[held.name].indexing_hold_reason == IndexingHoldReason.CHECKS_FAILED_TO_RUN
    )
