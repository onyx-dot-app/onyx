"""The metadata sync and connector deletion checks run every 20 seconds. Their
statement count does not grow with the document sets, user groups and pairs that
need no work, and they still find each row that does."""

from collections import defaultdict
from collections.abc import Callable, Generator
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from celery import Task
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ee.onyx.db.user_group import fetch_user_group_ids_for_sync_check
from onyx.background.celery.tasks.connector_deletion import tasks as deletion_tasks
from onyx.background.celery.tasks.vespa import tasks as sync_tasks
from onyx.configs.constants import OnyxRedisConstants, OnyxRedisLocks
from onyx.db.enums import ConnectorCredentialPairStatus, SyncStatus, SyncType
from onyx.db.models import (
    ConnectorCredentialPair,
    DocumentSet,
    SyncRecord,
    UserGroup,
)
from onyx.db.sync_record import insert_sync_record
from onyx.redis.redis_connector import RedisConnector
from onyx.redis.redis_document_set import RedisDocumentSet
from onyx.redis.redis_usergroup import RedisUserGroup
from onyx.utils.variable_functionality import global_version
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
)

pytestmark = pytest.mark.usefixtures("tenant_context", "isolated_checks")

_IDLE_ROWS = 5


@pytest.fixture
def own_ids() -> dict[SyncType, list[int]]:
    return defaultdict(list)


@pytest.fixture
def isolated_checks(
    own_ids: dict[SyncType, list[int]], monkeypatch: pytest.MonkeyPatch
) -> Generator[None, None, None]:
    """Own beat locks and fence list, no document scan and no fence validation.
    The real queries run, but the checks act only on rows that a fixture adds to
    ``own_ids``, so rows from outside the test stay as they are."""
    for lock in ("CHECK_VESPA_SYNC_BEAT_LOCK", "CHECK_CONNECTOR_DELETION_BEAT_LOCK"):
        monkeypatch.setattr(OnyxRedisLocks, lock, f"idle-check-test-{uuid4()}")
    monkeypatch.setattr(
        OnyxRedisConstants, "ACTIVE_FENCES", f"idle-check-test-{uuid4()}"
    )
    monkeypatch.setattr(
        sync_tasks, "try_generate_stale_document_sync_tasks", MagicMock()
    )
    monkeypatch.setattr(deletion_tasks, "celery_get_broker_client", MagicMock())
    monkeypatch.setattr(
        deletion_tasks, "validate_connector_deletion_fences", MagicMock()
    )
    was_ee = global_version.is_ee_version()
    global_version.set_ee()

    fetch_set_ids = sync_tasks.fetch_document_set_ids_for_sync_check
    monkeypatch.setattr(
        sync_tasks,
        "fetch_document_set_ids_for_sync_check",
        lambda session: [
            row_id
            for row_id in fetch_set_ids(session)
            if row_id in own_ids[SyncType.DOCUMENT_SET]
        ],
    )
    # Patched at the lookup, which caches what it finds across tests.
    fetch_versioned = sync_tasks.fetch_versioned_implementation

    def own_group_ids(session: Session) -> list[int]:
        return [
            row_id
            for row_id in fetch_user_group_ids_for_sync_check(session)
            if row_id in own_ids[SyncType.USER_GROUP]
        ]

    monkeypatch.setattr(
        sync_tasks,
        "fetch_versioned_implementation",
        lambda module, attribute: (
            own_group_ids
            if attribute == fetch_user_group_ids_for_sync_check.__name__
            else fetch_versioned(module, attribute)
        ),
    )
    fetch_pair_statuses = deletion_tasks.fetch_cc_pair_statuses_for_deletion_check
    monkeypatch.setattr(
        deletion_tasks,
        "fetch_cc_pair_statuses_for_deletion_check",
        lambda session: {
            row_id: status
            for row_id, status in fetch_pair_statuses(session).items()
            if row_id in own_ids[SyncType.CONNECTOR_DELETION]
        },
    )
    yield
    if not was_ee:
        global_version.unset_ee()


def _delete_sync_records(
    db_session: Session, sync_type: SyncType, ids: list[int]
) -> None:
    db_session.execute(
        delete(SyncRecord).where(
            SyncRecord.sync_type == sync_type, SyncRecord.entity_id.in_(ids)
        )
    )


@pytest.fixture
def document_sets(
    db_session: Session, own_ids: dict[SyncType, list[int]]
) -> Generator[list[DocumentSet], None, None]:
    rows = [
        DocumentSet(name=f"idle-check-{uuid4()}", description="", is_up_to_date=True)
        for _ in range(_IDLE_ROWS)
    ]
    db_session.add_all(rows)
    db_session.commit()
    ids = [row.id for row in rows]
    own_ids[SyncType.DOCUMENT_SET] = ids
    yield rows
    db_session.rollback()
    for row_id in ids:
        RedisDocumentSet(get_current_tenant_id(), row_id).reset()
    _delete_sync_records(db_session, SyncType.DOCUMENT_SET, ids)
    db_session.execute(delete(DocumentSet).where(DocumentSet.id.in_(ids)))
    db_session.commit()


@pytest.fixture
def user_groups(
    db_session: Session, own_ids: dict[SyncType, list[int]]
) -> Generator[list[UserGroup], None, None]:
    rows = [
        UserGroup(name=f"idle-check-{uuid4()}", is_up_to_date=True)
        for _ in range(_IDLE_ROWS)
    ]
    db_session.add_all(rows)
    db_session.commit()
    ids = [row.id for row in rows]
    own_ids[SyncType.USER_GROUP] = ids
    yield rows
    db_session.rollback()
    for row_id in ids:
        RedisUserGroup(get_current_tenant_id(), row_id).reset()
    _delete_sync_records(db_session, SyncType.USER_GROUP, ids)
    db_session.execute(delete(UserGroup).where(UserGroup.id.in_(ids)))
    db_session.commit()


@pytest.fixture
def cc_pairs(
    db_session: Session, own_ids: dict[SyncType, list[int]]
) -> Generator[list[ConnectorCredentialPair], None, None]:
    pairs = [make_cc_pair(db_session) for _ in range(_IDLE_ROWS)]
    ids = [pair.id for pair in pairs]
    own_ids[SyncType.CONNECTOR_DELETION] = ids
    yield pairs
    db_session.rollback()
    _delete_sync_records(db_session, SyncType.CONNECTOR_DELETION, ids)
    db_session.commit()
    for pair in pairs:
        redis_connector = RedisConnector(get_current_tenant_id(), pair.id)
        redis_connector.delete.reset()
        redis_connector.stop.set_fence(False)
        redis_connector.stop.clear_timeout()
        cleanup_cc_pair(db_session, pair)


def _run(task: Task) -> None:
    result = task.apply(kwargs={"tenant_id": get_current_tenant_id()})
    assert result.successful(), result.traceback


def _statuses(
    db_session: Session, sync_type: SyncType, ids: list[int]
) -> dict[int, SyncStatus]:
    db_session.expire_all()
    return dict(
        db_session.execute(
            select(SyncRecord.entity_id, SyncRecord.sync_status).where(
                SyncRecord.sync_type == sync_type, SyncRecord.entity_id.in_(ids)
            )
        )
        .tuples()
        .all()
    )


def _statements_of_run(task: Task, executed_sql: list[str]) -> list[str]:
    executed_sql.clear()
    _run(task)
    return list(executed_sql)


def test_idle_metadata_sync_check_reads_each_table_once(
    document_sets: list[DocumentSet],  # noqa: ARG001
    user_groups: list[UserGroup],  # noqa: ARG001
    executed_sql: list[str],
) -> None:
    statements = _statements_of_run(sync_tasks.check_for_vespa_sync_task, executed_sql)

    assert len(statements) == 2, statements


def test_idle_deletion_check_reads_the_pairs_once(
    cc_pairs: list[ConnectorCredentialPair],  # noqa: ARG001
    executed_sql: list[str],
) -> None:
    statements = _statements_of_run(
        deletion_tasks.check_for_connector_deletion_task, executed_sql
    )

    assert len(statements) == 1, statements


@pytest.mark.parametrize(
    "sync_type, rows_fixture, redis_class",
    [
        (SyncType.DOCUMENT_SET, "document_sets", RedisDocumentSet),
        (SyncType.USER_GROUP, "user_groups", RedisUserGroup),
    ],
)
def test_metadata_sync_check_syncs_outdated_and_cancels_stale(
    db_session: Session,
    request: pytest.FixtureRequest,
    sync_type: SyncType,
    rows_fixture: str,
    redis_class: Callable[[str, int], RedisDocumentSet | RedisUserGroup],
) -> None:
    rows: list[DocumentSet] | list[UserGroup] = request.getfixturevalue(rows_fixture)
    outdated, _stale, fenced, *_idle = rows
    # The sync deletes a document set that has no connectors.
    ids = [row.id for row in rows]
    outdated_id, stale_id, fenced_id, *_idle_ids = ids
    outdated.is_up_to_date = False
    fenced.is_up_to_date = False
    db_session.commit()
    insert_sync_record(db_session, stale_id, sync_type)
    insert_sync_record(db_session, fenced_id, sync_type)
    tenant_id = get_current_tenant_id()
    taskset = redis_class(tenant_id, fenced_id)
    taskset.redis.sadd(taskset.taskset_key, "a task that still runs")
    taskset.set_fence(1)

    _run(sync_tasks.check_for_vespa_sync_task)

    # The outdated row has no documents, so the same run also finishes its sync.
    assert _statuses(db_session, sync_type, ids) == {
        outdated_id: SyncStatus.SUCCESS,
        stale_id: SyncStatus.CANCELED,
        fenced_id: SyncStatus.IN_PROGRESS,
    }
    assert taskset.fenced


def test_deletion_check_starts_deleting_pairs_and_cancels_stale(
    db_session: Session,
    cc_pairs: list[ConnectorCredentialPair],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        deletion_tasks, "monitor_connector_deletion_taskset", MagicMock()
    )
    deleting, stale, *_idle = cc_pairs
    ids = [pair.id for pair in cc_pairs]
    deleting.status = ConnectorCredentialPairStatus.DELETING
    db_session.commit()
    insert_sync_record(db_session, stale.id, SyncType.CONNECTOR_DELETION)

    _run(deletion_tasks.check_for_connector_deletion_task)

    assert _statuses(db_session, SyncType.CONNECTOR_DELETION, ids) == {
        deleting.id: SyncStatus.IN_PROGRESS,
        stale.id: SyncStatus.CANCELED,
    }
    assert RedisConnector(get_current_tenant_id(), deleting.id).delete.fenced
