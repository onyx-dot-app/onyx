"""
The open DocPermissionSyncAttempt row is the per-cc_pair doc permission sync
lock: dispatch creates it, the task claims it, and nothing in Redis is needed.
"""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import update
from sqlalchemy.orm import Session

from ee.onyx.background.celery.tasks.doc_permission_syncing import tasks as perm_tasks
from ee.onyx.external_permissions.perm_sync_types import (
    FetchAllDocumentsFunction,
    FetchAllDocumentsIdsFunction,
)
from ee.onyx.external_permissions.sync_params import DocSyncConfig, SyncConfig
from ee.onyx.server.documents.cc_pair import sync_cc_pair
from onyx.access.models import (
    DocExternalAccess,
    ElementExternalAccess,
    ExternalAccess,
)
from onyx.configs.constants import PERMISSION_SYNC_TASK_EXPIRES, DocumentSource
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    AccessType,
    ConnectorCredentialPairStatus,
    PermissionSyncStatus,
)
from onyx.db.models import (
    ConnectorCredentialPair,
    DocPermissionSyncAttempt,
    Document,
    User,
)
from onyx.db.permission_sync_attempt import (
    PermissionSyncAttemptLostError,
    SyncNotQueued,
    cancel_open_doc_permission_sync_attempt,
    get_cc_pair_ids_with_open_doc_permission_sync_attempt,
    get_doc_permission_sync_attempt,
    get_open_doc_permission_sync_attempt,
    mark_doc_permission_sync_attempt_failed,
    mark_doc_permission_sync_attempt_in_progress,
    try_create_doc_permission_sync_attempt,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.indexing.indexing_heartbeat import IndexingHeartbeatInterface
from shared_configs.configs import (
    POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE as TEST_TENANT_ID,
)
from tests.external_dependency_unit.conftest import create_test_user, delete_test_user
from tests.external_dependency_unit.permission_sync.conftest import (
    create_test_connector_credential_pair,
)


@pytest.fixture
def cc_pair(
    tenant_context: None,  # noqa: ARG001
    db_session: Session,
) -> ConnectorCredentialPair:
    return create_test_connector_credential_pair(
        db_session, source=DocumentSource.JIRA, access_type=AccessType.SYNC
    )


def _task_id() -> str:
    return f"task-{uuid4().hex[:8]}"


def test_one_open_attempt_per_cc_pair(
    cc_pair: ConnectorCredentialPair, db_session: Session
) -> None:
    first = try_create_doc_permission_sync_attempt(cc_pair.id, _task_id(), db_session)
    assert first is not None
    assert (
        try_create_doc_permission_sync_attempt(cc_pair.id, _task_id(), db_session)
        is None
    )
    assert cc_pair.id in get_cc_pair_ids_with_open_doc_permission_sync_attempt(
        db_session
    )

    mark_doc_permission_sync_attempt_failed(first, db_session, error_message="boom")
    assert get_open_doc_permission_sync_attempt(cc_pair.id, db_session) is None
    assert (
        try_create_doc_permission_sync_attempt(cc_pair.id, _task_id(), db_session)
        is not None
    )


def test_cancel_releases_the_lock(
    cc_pair: ConnectorCredentialPair, db_session: Session
) -> None:
    attempt_id = try_create_doc_permission_sync_attempt(
        cc_pair.id, _task_id(), db_session
    )
    assert attempt_id is not None

    assert (
        cancel_open_doc_permission_sync_attempt(
            cc_pair.id, db_session, reason="Canceled: test"
        )
        == attempt_id
    )
    db_session.expire_all()
    attempt = get_doc_permission_sync_attempt(db_session, attempt_id)
    assert attempt is not None
    assert attempt.status == PermissionSyncStatus.CANCELED
    assert get_open_doc_permission_sync_attempt(cc_pair.id, db_session) is None


def test_dispatch_creates_the_attempt_and_sends_an_expiring_task(
    cc_pair: ConnectorCredentialPair, db_session: Session
) -> None:
    app = MagicMock()

    attempt_id = perm_tasks.try_creating_permissions_sync_task(
        app, cc_pair.id, TEST_TENANT_ID
    )
    assert isinstance(attempt_id, int)
    sent = app.send_task.call_args.kwargs
    assert sent["kwargs"]["attempt_id"] == attempt_id
    assert sent["expires"] == PERMISSION_SYNC_TASK_EXPIRES

    attempt = get_open_doc_permission_sync_attempt(cc_pair.id, db_session)
    assert attempt is not None
    assert attempt.id == attempt_id
    assert attempt.celery_task_id == sent["task_id"]

    # A second dispatch while the first is open sends nothing
    app.send_task.reset_mock()
    assert (
        perm_tasks.try_creating_permissions_sync_task(app, cc_pair.id, TEST_TENANT_ID)
        == SyncNotQueued.ALREADY_RUNNING
    )
    app.send_task.assert_not_called()


def test_failed_dispatch_releases_the_lock(
    cc_pair: ConnectorCredentialPair, db_session: Session
) -> None:
    app = MagicMock()
    app.send_task.side_effect = ConnectionError("broker down")

    assert (
        perm_tasks.try_creating_permissions_sync_task(app, cc_pair.id, TEST_TENANT_ID)
        == SyncNotQueued.DISPATCH_FAILED
    )
    assert get_open_doc_permission_sync_attempt(cc_pair.id, db_session) is None


@pytest.fixture
def admin(db_session: Session) -> Generator[User, None, None]:
    user = create_test_user(db_session, "perm_sync_admin", is_admin=True)
    yield user
    db_session.rollback()
    delete_test_user(db_session, user)
    db_session.commit()


def _manual_sync_error(cc_pair_id: int, admin: User, db_session: Session) -> OnyxError:
    with pytest.raises(OnyxError) as raised:
        sync_cc_pair(cc_pair_id, user=admin, db_session=db_session)
    return raised.value


@pytest.mark.usefixtures("enable_ee")
def test_manual_sync_that_loses_the_race_to_the_beat_is_a_conflict(
    cc_pair: ConnectorCredentialPair, admin: User, db_session: Session
) -> None:
    """The beat can open an attempt after the endpoint's checks and before its
    own insert. The request then gets a conflict, not a server error."""
    create_attempt = perm_tasks.try_create_doc_permission_sync_attempt

    def beat_opens_an_attempt_first(
        cc_pair_id: int, celery_task_id: str, session: Session
    ) -> int | None:
        with get_session_with_current_tenant() as beat_session:
            assert create_attempt(cc_pair_id, _task_id(), beat_session) is not None
        return create_attempt(cc_pair_id, celery_task_id, session)

    with patch.object(
        perm_tasks,
        "try_create_doc_permission_sync_attempt",
        side_effect=beat_opens_an_attempt_first,
    ):
        error = _manual_sync_error(cc_pair.id, admin, db_session)
    assert error.error_code == OnyxErrorCode.CONFLICT
    assert "already in progress" in error.detail


@pytest.mark.usefixtures("enable_ee")
def test_manual_sync_of_a_pair_paused_meanwhile_names_the_pause(
    cc_pair: ConnectorCredentialPair, admin: User, db_session: Session
) -> None:
    create_attempt = perm_tasks.try_create_doc_permission_sync_attempt

    def pause_lands_first(
        cc_pair_id: int, celery_task_id: str, session: Session
    ) -> int | None:
        with get_session_with_current_tenant() as pause_session:
            pause_session.execute(
                update(ConnectorCredentialPair)
                .where(ConnectorCredentialPair.id == cc_pair_id)
                .values(status=ConnectorCredentialPairStatus.PAUSED)
            )
            pause_session.commit()
        return create_attempt(cc_pair_id, celery_task_id, session)

    with patch.object(
        perm_tasks,
        "try_create_doc_permission_sync_attempt",
        side_effect=pause_lands_first,
    ):
        error = _manual_sync_error(cc_pair.id, admin, db_session)
    assert error.error_code == OnyxErrorCode.CONFLICT
    assert "paused" in error.detail


@pytest.mark.usefixtures("enable_ee")
def test_manual_sync_of_a_pair_being_deleted_is_a_conflict(
    cc_pair: ConnectorCredentialPair, admin: User, db_session: Session
) -> None:
    fenced = MagicMock()
    fenced.return_value.delete.fenced = True
    with patch.object(perm_tasks, "RedisConnector", fenced):
        error = _manual_sync_error(cc_pair.id, admin, db_session)
    assert error.error_code == OnyxErrorCode.CONFLICT
    assert "deleted or pruned" in error.detail
    assert get_open_doc_permission_sync_attempt(cc_pair.id, db_session) is None


def test_task_skips_an_attempt_closed_while_queued(
    cc_pair: ConnectorCredentialPair, db_session: Session
) -> None:
    attempt_id = try_create_doc_permission_sync_attempt(
        cc_pair.id, _task_id(), db_session
    )
    assert attempt_id is not None
    mark_doc_permission_sync_attempt_failed(
        attempt_id, db_session, error_message="reaped while queued"
    )

    crawled: list[bool] = []

    def _fake_doc_sync(
        cc_pair: ConnectorCredentialPair,  # noqa: ARG001
        fetch_all_existing_docs_fn: FetchAllDocumentsFunction,  # noqa: ARG001
        fetch_all_existing_docs_ids_fn: FetchAllDocumentsIdsFunction,  # noqa: ARG001
        callback: IndexingHeartbeatInterface | None,  # noqa: ARG001
    ) -> Generator[ElementExternalAccess, None, None]:
        crawled.append(True)
        yield from ()

    sync_config = SyncConfig(
        doc_sync_config=DocSyncConfig(
            doc_sync_frequency=1,
            doc_sync_func=_fake_doc_sync,
            initial_index_should_sync=False,
        )
    )
    with patch.object(
        perm_tasks, "get_source_perm_sync_config", return_value=sync_config
    ):
        perm_tasks.connector_permission_sync_generator_task.apply(
            args=(cc_pair.id,),
            kwargs={"tenant_id": TEST_TENANT_ID, "attempt_id": attempt_id},
        ).get()

    assert crawled == []
    db_session.expire_all()
    attempt = get_doc_permission_sync_attempt(db_session, attempt_id)
    assert attempt is not None
    assert attempt.error_message == "reaped while queued"


def test_writes_are_refused_after_the_attempt_is_lost(
    cc_pair: ConnectorCredentialPair, db_session: Session
) -> None:
    """A worker whose attempt was failed (and maybe replaced) must not write an
    older permission snapshot over the replacement's."""
    attempt_id = try_create_doc_permission_sync_attempt(
        cc_pair.id, _task_id(), db_session
    )
    assert attempt_id is not None
    mark_doc_permission_sync_attempt_in_progress(attempt_id, db_session)
    doc_id = f"lease-doc-{uuid4().hex[:8]}"

    def write(element_id: str) -> perm_tasks.PermissionSyncResult:
        return perm_tasks.update_element_permissions_batch(
            tenant_id=TEST_TENANT_ID,
            attempt_id=attempt_id,
            new_permissions=[
                DocExternalAccess(
                    doc_id=element_id, external_access=ExternalAccess.empty()
                )
            ],
            source_string=DocumentSource.JIRA.value,
            connector_id=cc_pair.connector_id,
            credential_id=cc_pair.credential_id,
        )

    assert write(doc_id).num_updated == 1

    mark_doc_permission_sync_attempt_failed(
        attempt_id, db_session, error_message="reaped"
    )
    with pytest.raises(PermissionSyncAttemptLostError):
        write(f"{doc_id}-late")
    assert db_session.get(Document, f"{doc_id}-late") is None


def test_attempt_whose_queued_task_was_lost_is_failed(
    cc_pair: ConnectorCredentialPair, db_session: Session
) -> None:
    """A task lost from the broker (e.g. a Redis restart without persistence)
    must not hold the pair's lock until the task would have expired."""
    other_cc_pair = create_test_connector_credential_pair(
        db_session, source=DocumentSource.JIRA, access_type=AccessType.SYNC
    )
    lost_task, queued_task = _task_id(), _task_id()
    lost_id = try_create_doc_permission_sync_attempt(cc_pair.id, lost_task, db_session)
    queued_id = try_create_doc_permission_sync_attempt(
        other_cc_pair.id, queued_task, db_session
    )
    assert lost_id is not None and queued_id is not None
    db_session.execute(
        update(DocPermissionSyncAttempt)
        .where(DocPermissionSyncAttempt.id.in_([lost_id, queued_id]))
        .values(time_created=datetime.now(timezone.utc) - timedelta(hours=1))
    )
    db_session.commit()

    with (
        patch.object(perm_tasks, "celery_get_broker_client"),
        patch.object(
            perm_tasks, "celery_get_queued_task_ids", return_value={queued_task}
        ),
        patch.object(perm_tasks, "celery_get_unacked_task_ids", return_value=set()),
    ):
        perm_tasks.fail_lost_queued_doc_permission_sync_attempts(MagicMock())

    assert get_open_doc_permission_sync_attempt(cc_pair.id, db_session) is None
    queued = get_open_doc_permission_sync_attempt(other_cc_pair.id, db_session)
    assert queued is not None and queued.id == queued_id
