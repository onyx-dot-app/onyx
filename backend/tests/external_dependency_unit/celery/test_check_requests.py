"""The end of the work asks for the check that finishes it (real Postgres and Redis).

A group, a document set, a connector deletion and an index run end only in a periodic
check. These tests check that the last task sends that check, that a burst sends one, and
that a request during a running check is not lost.
"""

from collections.abc import Generator
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from celery import Celery, current_app
from sqlalchemy.orm import Session

from ee.onyx.db.user_group import mark_user_group_as_synced
from ee.onyx.server.user_group import api as group_api
from ee.onyx.server.user_group.models import (
    UserGroupCreate,
    UserGroupRename,
    UserGroupUpdate,
)
from onyx.background.celery import beat_tenants
from onyx.background.celery.apps.app_base import on_task_postrun, on_task_revoked
from onyx.background.celery.check_requests import (
    clear_check_request,
    request_check,
    request_indexing_check_if_all_batches_done,
)
from onyx.background.celery.tasks.docprocessing import tasks as docprocessing_tasks
from onyx.background.celery.tasks.vespa import tasks as vespa_tasks
from onyx.background.celery.versioned_apps.client import app as client_app
from onyx.configs.constants import OnyxCeleryTask, OnyxRedisLocks
from onyx.db.enums import IndexingStatus
from onyx.db.index_attempt import create_index_attempt
from onyx.db.indexing_coordination import IndexingCoordination
from onyx.db.models import IndexAttempt, UserGroup
from onyx.db.search_settings import get_current_search_settings
from onyx.redis.redis_connector import RedisConnector
from onyx.redis.redis_document_set import RedisDocumentSet
from onyx.redis.redis_pool import get_redis_client
from onyx.redis.redis_usergroup import RedisUserGroup
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.conftest import create_test_user, delete_test_user
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
)

_CHECKS = (
    OnyxCeleryTask.CHECK_FOR_VESPA_SYNC_TASK,
    OnyxCeleryTask.CHECK_FOR_CONNECTOR_DELETION,
    OnyxCeleryTask.CHECK_FOR_INDEXING,
)
# No row has this id.
_ENTITY_ID = 2_000_000_123


def _clear_requests() -> None:
    for check in _CHECKS:
        clear_check_request(check, get_current_tenant_id())


@pytest.fixture
def sent(
    tenant_context: None,  # noqa: ARG001
) -> Generator[list[str], None, None]:
    """The names of the tasks that any Celery app sends."""
    names: list[str] = []

    def _send_task(name: str, *_: Any, **__: Any) -> None:
        names.append(name)

    # Another test can leave its own attribute on a shared app, so patch the shared
    # apps too and not only the class. patch.object removes what it added.
    with (
        patch.object(Celery, "send_task", staticmethod(_send_task)),
        patch.object(client_app, "send_task", _send_task),
        patch.object(current_app, "send_task", _send_task),
    ):
        _clear_requests()
        try:
            yield names
        finally:
            _clear_requests()


def _taskset(kind: str) -> tuple[str, str]:
    """The taskset key and the task id prefix of a sync or a deletion."""
    tenant_id = get_current_tenant_id()
    if kind == "group":
        group = RedisUserGroup(tenant_id, _ENTITY_ID)
        return group.taskset_key, group.task_id_prefix
    if kind == "document_set":
        document_set = RedisDocumentSet(tenant_id, _ENTITY_ID)
        return document_set.taskset_key, document_set.task_id_prefix
    return (
        RedisConnector(tenant_id, _ENTITY_ID).delete.taskset_key,
        f"connectordeletion+sub_{_ENTITY_ID}",
    )


@pytest.mark.parametrize(
    "kind, check",
    [
        ("group", OnyxCeleryTask.CHECK_FOR_VESPA_SYNC_TASK),
        ("document_set", OnyxCeleryTask.CHECK_FOR_VESPA_SYNC_TASK),
        ("deletion", OnyxCeleryTask.CHECK_FOR_CONNECTOR_DELETION),
    ],
)
def test_last_task_requests_the_check(kind: str, check: str, sent: list[str]) -> None:
    tenant_id = get_current_tenant_id()
    redis_client = get_redis_client(tenant_id=tenant_id)
    taskset_key, prefix = _taskset(kind)
    task_ids = [f"{prefix}_{uuid4()}" for _ in range(3)]
    redis_client.sadd(taskset_key, *task_ids)
    task = MagicMock()
    task.name = "sync"
    try:
        for task_id in task_ids[:2]:
            on_task_postrun(
                task_id=task_id,
                task=task,
                kwargs={"tenant_id": tenant_id},
                state="SUCCESS",
            )
        assert sent == []
        # An expired task ends the taskset too.
        on_task_revoked(
            request=MagicMock(id=task_ids[2], kwargs={"tenant_id": tenant_id})
        )
        assert sent == [check]
    finally:
        redis_client.delete(taskset_key)


def test_burst_of_requests_sends_one_check(sent: list[str]) -> None:
    tenant_id = get_current_tenant_id()
    check = OnyxCeleryTask.CHECK_FOR_VESPA_SYNC_TASK
    for _ in range(50):
        request_check(client_app, check, tenant_id)
    assert sent == [check]

    # The check started and may have read its state, so a new change needs a new check.
    clear_check_request(check, tenant_id)
    request_check(client_app, check, tenant_id)
    assert sent == [check, check]


def test_request_after_a_broker_error_sends_the_check(sent: list[str]) -> None:
    check = OnyxCeleryTask.CHECK_FOR_VESPA_SYNC_TASK
    broken_app = MagicMock()
    broken_app.send_task.side_effect = ConnectionError("broker down")
    request_check(broken_app, check, get_current_tenant_id())
    broken_app.send_task.assert_called_once()

    request_check(client_app, check, get_current_tenant_id())
    assert sent == [check]


@pytest.mark.parametrize("multi_tenant", [False, True])
@pytest.mark.parametrize(
    "rule, cloud_checks",
    [
        ("is_tenant_gated", [OnyxCeleryTask.CHECK_FOR_CONNECTOR_DELETION]),
        ("is_tenant_read_only", [OnyxCeleryTask.CHECK_FOR_CONNECTOR_DELETION]),
        ("get_deleting_tenants", []),
        ("ignored", []),
    ],
)
def test_request_follows_the_tenant_rules_of_beat(
    rule: str, cloud_checks: list[str], multi_tenant: bool, sent: list[str]
) -> None:
    """A run that ends after a tenant was paused must not start other runs. The
    operator's ignore list also applies to a single tenant."""
    tenant_id = get_current_tenant_id()

    def _rules(_module: str, name: str, _noop: object) -> Any:
        if name == "get_deleting_tenants":
            return lambda: {tenant_id} if name == rule else set()
        return lambda _tenant_id: name == rule

    ignored = [tenant_id] if rule == "ignored" else []
    with (
        patch.object(beat_tenants, "MULTI_TENANT", multi_tenant),
        patch.object(beat_tenants, "IGNORED_SYNCING_TENANT_LIST", ignored),
        patch.object(beat_tenants, "fetch_ee_implementation_or_noop", _rules),
    ):
        for check in _CHECKS:
            request_check(client_app, check, tenant_id)
    expected = cloud_checks if multi_tenant or ignored else list(_CHECKS)
    assert sent == expected


def test_request_during_a_check_repeats_it(
    sent: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The requested check finds the lock taken and does nothing, so the running check
    sends one more when it ends."""
    tenant_id = get_current_tenant_id()
    check = OnyxCeleryTask.CHECK_FOR_VESPA_SYNC_TASK
    monkeypatch.setattr(
        OnyxRedisLocks, "CHECK_VESPA_SYNC_BEAT_LOCK", f"test-sync-lock-{uuid4()}"
    )

    def _run_check() -> None:
        vespa_tasks.check_for_vespa_sync_task.apply(
            kwargs={"tenant_id": tenant_id}, throw=True
        )

    def _request_meanwhile(*_: Any, **__: Any) -> None:
        request_check(client_app, check, tenant_id)
        _run_check()  # bounces off the lock

    with patch.object(
        vespa_tasks, "try_generate_stale_document_sync_tasks", _request_meanwhile
    ):
        _run_check()
    assert [name for name in sent if name == check] == [check, check]

    sent.clear()
    clear_check_request(check, tenant_id)
    with patch.object(vespa_tasks, "try_generate_stale_document_sync_tasks"):
        _run_check()
    assert check not in sent


@pytest.fixture
def index_attempt_id(
    db_session: Session,
    sent: list[str],  # noqa: ARG001
) -> Generator[int, None, None]:
    pair = make_cc_pair(db_session)
    attempt_id = create_index_attempt(
        pair.id, get_current_search_settings(db_session).id, db_session
    )
    attempt = db_session.get(IndexAttempt, attempt_id)
    assert attempt is not None
    attempt.status = IndexingStatus.IN_PROGRESS
    db_session.commit()
    try:
        yield attempt_id
    finally:
        db_session.rollback()
        db_session.delete(attempt)
        db_session.commit()
        cleanup_cc_pair(db_session, pair)


def test_last_batch_requests_the_indexing_check(
    db_session: Session, index_attempt_id: int, sent: list[str]
) -> None:
    tenant_id = get_current_tenant_id()

    def _run_batch(*_: Any, **__: Any) -> None:
        IndexingCoordination.update_batch_completion_and_docs(
            db_session, index_attempt_id, 1, 1, 1
        )

    IndexingCoordination.set_total_batches(db_session, index_attempt_id, 2)
    with patch.object(docprocessing_tasks, "_docprocessing_task", _run_batch):
        for batch_num, expected in ((0, []), (1, [OnyxCeleryTask.CHECK_FOR_INDEXING])):
            docprocessing_tasks.docprocessing_task.apply(
                kwargs={
                    "index_attempt_id": index_attempt_id,
                    "cc_pair_id": 1,
                    "tenant_id": tenant_id,
                    "batch_num": batch_num,
                },
                throw=True,
            )
            assert sent == expected


def test_listing_that_ends_last_requests_the_indexing_check(
    db_session: Session, index_attempt_id: int, sent: list[str]
) -> None:
    """The batches can all be counted before the listing knows how many there are."""
    tenant_id = get_current_tenant_id()
    IndexingCoordination.update_batch_completion_and_docs(
        db_session, index_attempt_id, 1, 1, 1
    )
    request_indexing_check_if_all_batches_done(client_app, index_attempt_id, tenant_id)
    assert sent == []
    IndexingCoordination.set_total_batches(db_session, index_attempt_id, 1)
    request_indexing_check_if_all_batches_done(client_app, index_attempt_id, tenant_id)
    assert sent == [OnyxCeleryTask.CHECK_FOR_INDEXING]


def test_group_routes_request_the_sync(db_session: Session, sent: list[str]) -> None:
    tenant_id = get_current_tenant_id()
    check = OnyxCeleryTask.CHECK_FOR_VESPA_SYNC_TASK
    admin = create_test_user(db_session, "groupsync")
    pair = make_cc_pair(db_session)

    def _requested() -> bool:
        requested = check in sent
        sent.clear()
        clear_check_request(check, tenant_id)
        return requested

    group_id: int | None = None
    try:
        with (
            patch.object(group_api, "assert_manages_group"),
            patch("ee.onyx.db.user_group.assert_manages_group"),
            patch("ee.onyx.db.user_group.assert_cc_pairs_attachable_to_group"),
        ):
            group_id = group_api.create_user_group(
                UserGroupCreate(
                    name=f"sync-{uuid4().hex[:8]}", user_ids=[], cc_pair_ids=[]
                ),
                user=admin,
                db_session=db_session,
                tenant_id=tenant_id,
            ).id
            assert _requested()

            def _synced() -> None:
                group = db_session.get(UserGroup, group_id)
                assert group is not None
                mark_user_group_as_synced(db_session, group)

            _synced()
            group_api.rename_user_group_endpoint(
                UserGroupRename(id=group_id, name=f"sync-{uuid4().hex[:8]}"),
                user=admin,
                db_session=db_session,
                tenant_id=tenant_id,
            )
            assert _requested()

            _synced()
            for cc_pair_ids, expected in (([], False), ([pair.id], True)):
                group_api.patch_user_group(
                    group_id,
                    UserGroupUpdate(user_ids=[], cc_pair_ids=cc_pair_ids),
                    user=admin,
                    db_session=db_session,
                    tenant_id=tenant_id,
                )
                assert _requested() is expected

            _synced()
            group_api.delete_user_group(
                group_id, user=admin, db_session=db_session, tenant_id=tenant_id
            )
            assert _requested()
    finally:
        db_session.rollback()
        cleanup_cc_pair(db_session, pair)
        group = db_session.get(UserGroup, group_id) if group_id else None
        if group is not None:
            db_session.delete(group)
            db_session.commit()
        delete_test_user(db_session, admin)
