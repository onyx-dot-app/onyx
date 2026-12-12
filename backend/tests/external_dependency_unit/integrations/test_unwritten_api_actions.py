"""Migration 730bce2814a0 writes no actions for an API integration. A
periodic job writes them once from the stored settings, so each action has
an id that policies and settings can point at. The GET views read what is
stored and write nothing."""

import json
import threading
from collections.abc import Callable, Generator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.integration_actions.tasks import (
    check_for_unwritten_api_actions,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import IntegrationActionPolicyValue, IntegrationActionSource
from onyx.db.models import (
    ApiApp,
    IntegrationAction,
    IntegrationActionPolicy,
    User,
)
from onyx.external_apps.models import OTHER_REQUEST_ACTION_KEY
from onyx.integrations.craft import list_task_integration_views
from onyx.integrations.kinds import api as api_kind
from onyx.server.features.integrations import admin_api, api
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.integration_helpers import (
    delete_integrations,
    give_access,
    make_openapi_integration,
)

ORDERS_SPEC: dict[str, Any] = {
    "openapi": "3.0.0",
    "info": {"title": "Orders", "description": "Orders", "version": "1"},
    "servers": [{"url": "https://orders.example.com"}],
    "paths": {
        "/orders": {
            "get": {"operationId": "listOrders", "summary": "List orders"},
            "post": {"operationId": "createOrder", "summary": "Create an order"},
        }
    },
}
NO_ACTIONS_SPEC: dict[str, Any] = {
    "openapi": "3.0.0",
    "info": {"title": "Empty", "version": "1"},
    "servers": [{"url": "https://empty.example.com"}],
    "paths": {},
}
ORDERS_KEYS = sorted(["createOrder", "listOrders", OTHER_REQUEST_ACTION_KEY])

Stored = dict[str, tuple[int, bool, Any]]


@pytest.fixture
def created(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[list[int], None, None]:
    integration_ids: list[int] = []
    try:
        yield integration_ids
    finally:
        delete_integrations(db_session, integration_ids)


@pytest.fixture
def admin(make_test_user: MakeTestUser) -> User:
    return make_test_user("unwritten-admin", is_admin=True)


def _migrated_openapi(
    db_session: Session, created: list[int], spec: dict[str, Any]
) -> int:
    """An OpenAPI integration as the migration leaves it: no action rows. The
    app refuses a spec with no actions, so the tool gets ``spec`` after the
    create, as an old row can hold it."""
    integration, _ = make_openapi_integration(db_session, openapi_schema=ORDERS_SPEC)
    created.append(integration.id)
    db_session.execute(
        update(ApiApp)
        .where(ApiApp.id == integration.api_app_id)
        .values(openapi_document=json.dumps(spec))
    )
    give_access(db_session, [integration])
    db_session.execute(
        delete(IntegrationAction).where(
            IntegrationAction.integration_id == integration.id
        )
    )
    db_session.commit()
    return integration.id


def _stored(db_session: Session, integration_id: int) -> Stored:
    """The id, the available flag and the update time of each stored
    action, by key."""
    db_session.expire_all()
    return {
        key: (action_id, available, updated_at)
        for key, action_id, available, updated_at in db_session.execute(
            select(
                IntegrationAction.key,
                IntegrationAction.id,
                IntegrationAction.available,
                IntegrationAction.updated_at,
            ).where(IntegrationAction.integration_id == integration_id)
        ).tuples()
    }


def test_the_job_writes_the_actions_once(
    db_session: Session, created: list[int]
) -> None:
    integration_id = _migrated_openapi(db_session, created, ORDERS_SPEC)

    check_for_unwritten_api_actions(tenant_id=get_current_tenant_id())
    first = _stored(db_session, integration_id)
    check_for_unwritten_api_actions(tenant_id=get_current_tenant_id())

    assert sorted(first) == ORDERS_KEYS
    assert all(available for _, available, _ in first.values())
    assert _stored(db_session, integration_id) == first


def test_the_job_writes_only_the_other_request_action_of_a_spec_with_no_operations(
    db_session: Session, created: list[int]
) -> None:
    integration_id = _migrated_openapi(db_session, created, NO_ACTIONS_SPEC)

    check_for_unwritten_api_actions(tenant_id=get_current_tenant_id())

    assert list(_stored(db_session, integration_id)) == [OTHER_REQUEST_ACTION_KEY]


def test_a_stub_with_a_listed_key_keeps_its_id_and_policy(
    db_session: Session, created: list[int]
) -> None:
    """The migration writes an unavailable stub for a key that a policy
    names. The job makes it available with the same id, so the policy
    applies to the action."""
    integration_id = _migrated_openapi(db_session, created, ORDERS_SPEC)
    stub = IntegrationAction(
        integration_id=integration_id,
        key="createOrder",
        source=IntegrationActionSource.OPENAPI,
        display_name="createOrder",
        available=False,
    )
    db_session.add(stub)
    db_session.flush()
    db_session.add(
        IntegrationActionPolicy(
            integration_id=integration_id,
            action_id=stub.id,
            user_id=None,
            policy=IntegrationActionPolicyValue.BLOCKED,
        )
    )
    db_session.commit()
    stub_id = stub.id

    check_for_unwritten_api_actions(tenant_id=get_current_tenant_id())

    stored = _stored(db_session, integration_id)
    assert sorted(stored) == ORDERS_KEYS
    assert stored["createOrder"][:2] == (stub_id, True)
    assert db_session.scalars(
        select(IntegrationActionPolicy.action_id).where(
            IntegrationActionPolicy.integration_id == integration_id
        )
    ).all() == [stub_id]


def test_two_jobs_at_the_same_time_write_one_row_for_each_key(
    db_session: Session, created: list[int]
) -> None:
    """Both jobs find the integration unwritten before either writes, then
    both write. The second waits for the first and upserts the same rows."""
    integration_id = _migrated_openapi(db_session, created, ORDERS_SPEC)
    both_found = threading.Barrier(2, timeout=10)
    sync = api_kind.sync_integration_actions__no_commit

    def sync_after_both_found(*args: Any, **kwargs: Any) -> None:
        both_found.wait()
        sync(*args, **kwargs)

    tenant_id = get_current_tenant_id()
    failures = MagicMock()
    with (
        patch.object(
            api_kind, "sync_integration_actions__no_commit", sync_after_both_found
        ),
        patch.object(api_kind.logger, "exception", failures),
    ):
        jobs = [
            threading.Thread(
                target=check_for_unwritten_api_actions, kwargs={"tenant_id": tenant_id}
            )
            for _ in range(2)
        ]
        for job in jobs:
            job.start()
        for job in jobs:
            job.join(timeout=30)

    failures.assert_not_called()
    assert sorted(_stored(db_session, integration_id)) == ORDERS_KEYS


@pytest.mark.parametrize(
    "read",
    ["agent catalog", "admin actions", "member actions", "task catalog"],
)
def test_a_view_of_an_unwritten_integration_writes_nothing(
    db_session: Session, admin: User, created: list[int], read: str
) -> None:
    integration_id = _migrated_openapi(db_session, created, ORDERS_SPEC)
    reads: dict[str, Callable[[Session], list[str]]] = {
        "agent catalog": lambda session: [
            action.key
            for option in api.get_agent_catalog(admin, session)
            if option.id == integration_id
            for action in option.actions
        ],
        "admin actions": lambda session: [
            action.key
            for action in admin_api.get_integration_actions(
                integration_id, admin, session
            ).actions
        ],
        "member actions": lambda session: [
            action.key
            for action in api.get_integration_for_member(
                integration_id, admin, session
            ).actions
        ],
        "task catalog": lambda session: [
            action.key
            for view in list_task_integration_views(session, admin, None)
            if view.id == integration_id
            for action in view.actions
        ],
    }

    with get_session_with_current_tenant() as request_session:
        keys = reads[read](request_session)
        request_session.commit()

    assert keys == []
    assert _stored(db_session, integration_id) == {}
