"""The integrations of a scheduled task: the write checks the access of the
owner and the action keys, and the read gives the stored settings."""

from collections.abc import Collection, Generator
from functools import partial
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

import onyx.integrations.craft as craft
from onyx.configs.constants import NotificationType
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    IntegrationAuthMethod,
    IntegrationAuthMode,
    IntegrationOAuthProviderMode,
    PluginInstallationPolicy,
    ScheduledTaskErrorClass,
    ScheduledTaskRunStatus,
    ScheduledTaskSkipReason,
    ScheduledTaskTriggerSource,
)
from onyx.db.integration import (
    delete_integration__no_commit,
    get_integration_by_id,
)
from onyx.db.models import (
    Integration,
    IntegrationOAuthClient,
    Notification,
    ScheduledTask,
    ScheduledTask__RemovedIntegration,
    User,
)
from onyx.db.scheduled_task import (
    create_scheduled_task,
    fail_queued_run__no_commit,
    get_run,
    get_scheduled_task,
    insert_run,
    mark_run_status,
    record_removed_task_integration__no_commit,
    soft_delete_scheduled_task,
    update_scheduled_task,
)
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.connection_models import IntegrationStatus
from onyx.integrations.craft import (
    list_task_integration_views,
    task_integration_problems,
)
from onyx.integrations.models import ActionSettings, LinkValue
from onyx.scheduled_tasks.executor import run_scheduled_task_logic
from onyx.scheduled_tasks.operations import remove_deleted_integration
from onyx.server.features.scheduled_tasks.models import (
    TaskIntegrationProblem,
    TaskIntegrationProblemKind,
    TaskIntegrationView,
)
from onyx.tools.models import IntegrationLinkConfiguration
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.integration_helpers import (
    delete_integrations,
    give_access,
    make_app_integration,
    make_mcp_integration,
)
from tests.external_dependency_unit.integrations.conftest import (
    TOKEN_URL,
    FakeTokenEndpoint,
)

INDIVIDUAL = IntegrationAuthMode.INDIVIDUAL
SHARED = IntegrationAuthMode.SHARED
SIGN_IN_NOTICE = NotificationType.SCHEDULED_TASK_NEEDS_SIGN_IN
REMOVED_NOTICE = NotificationType.SCHEDULED_TASK_INTEGRATION_REMOVED


@pytest.fixture
def owner(make_test_user: MakeTestUser) -> User:
    return make_test_user("task_integrations_owner")


@pytest.fixture
def created(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    owner: User,
) -> Generator[list[int], None, None]:
    integration_ids: list[int] = []
    try:
        yield integration_ids
    finally:
        db_session.rollback()
        db_session.execute(
            delete(ScheduledTask).where(ScheduledTask.user_id == owner.id)
        )
        db_session.commit()
        delete_integrations(db_session, integration_ids)


def _mcp(
    db_session: Session,
    created: list[int],
    *,
    published: bool = True,
    auth_mode: IntegrationAuthMode = IntegrationAuthMode.NONE,
    auth_method: IntegrationAuthMethod = IntegrationAuthMethod.API_KEY,
) -> Integration:
    # A key that nobody saved.
    keyed = auth_mode is not IntegrationAuthMode.NONE
    integration, _ = make_mcp_integration(
        db_session,
        server_url=f"https://api-{uuid4().hex[:8]}.example.com/mcp",
        name=f"task-mcp-{uuid4().hex[:8]}",
        tools=("search", "send_report"),
        auth_mode=auth_mode,
        auth_method=auth_method if keyed else None,
        header_template={"X-Api-Key": "{api_key}"} if keyed else None,
    )
    created.append(integration.id)
    give_access(
        db_session,
        [integration],
        published=published,
        installation_policy=PluginInstallationPolicy.DEFAULT,
    )
    return integration


def _link(
    integration: Integration, actions: dict[str, LinkValue]
) -> IntegrationLinkConfiguration:
    return IntegrationLinkConfiguration(
        integration_id=integration.id, action_settings=ActionSettings(actions=actions)
    )


def _views(
    db_session: Session, owner: User, task_id: UUID
) -> dict[int, TaskIntegrationView]:
    return {
        view.id: view
        for view in list_task_integration_views(db_session, owner, task_id)
    }


def _create(
    db_session: Session, owner: User, links: list[IntegrationLinkConfiguration]
) -> UUID:
    task = create_scheduled_task(
        db_session=db_session,
        user_id=owner.id,
        name="Report",
        prompt="Create a report",
        rrule="DTSTART:20260101T000000\nRRULE:FREQ=DAILY;BYHOUR=9;BYMINUTE=0",
        timezone="UTC",
        editor_mode="advanced",
        integrations=links,
    )
    db_session.commit()
    return task.id


def test_a_task_stores_and_replaces_its_integrations(
    db_session: Session, created: list[int], owner: User
) -> None:
    first = _mcp(db_session, created, published=True)
    second = _mcp(db_session, created, published=True)
    allow = {"send_report": LinkValue.ALLOW}
    task_id = _create(db_session, owner, [_link(first, allow)])

    views = _views(db_session, owner, task_id)
    assert views[first.id].enabled is True
    assert views[first.id].action_settings == ActionSettings(actions=allow)
    assert views[second.id].enabled is False
    assert views[second.id].action_settings is None

    update_scheduled_task(
        db_session=db_session,
        task=get_scheduled_task(
            db_session=db_session, task_id=task_id, user_id=owner.id, lock=True
        ),
        integrations=[_link(second, {})],
    )
    db_session.commit()
    views = _views(db_session, owner, task_id)
    assert views[first.id].action_settings is None
    assert views[second.id].action_settings == ActionSettings()


def test_a_task_refuses_an_integration_with_no_access_and_an_unknown_action(
    db_session: Session, created: list[int], owner: User
) -> None:
    usable = _mcp(db_session, created, published=True)
    private = _mcp(db_session, created, published=False)

    for links, status in (
        ([_link(private, {})], 404),
        ([_link(usable, {"not_an_action": LinkValue.ALLOW})], 400),
        ([_link(usable, {}), _link(usable, {})], 400),
    ):
        with pytest.raises(OnyxError) as error:
            _create(db_session, owner, links)
        assert error.value.status_code == status
        db_session.rollback()


def test_a_task_loses_an_integration_when_its_owner_loses_access(
    db_session: Session, created: list[int], owner: User
) -> None:
    integration = _mcp(db_session, created, published=True)
    task_id = _create(db_session, owner, [_link(integration, {})])
    assert _views(db_session, owner, task_id)[integration.id].enabled is True

    integration.installation_policy = PluginInstallationPolicy.NOT_AVAILABLE
    db_session.commit()

    assert integration.id not in _views(db_session, owner, task_id)


def test_a_save_keeps_a_link_the_owner_lost_access_to(
    db_session: Session, created: list[int], owner: User
) -> None:
    integration = _mcp(db_session, created, published=True)
    allow = {"send_report": LinkValue.ALLOW}
    task_id = _create(db_session, owner, [_link(integration, allow)])

    integration.installation_policy = PluginInstallationPolicy.NOT_AVAILABLE
    db_session.commit()
    # The catalog leaves the link out, so the editor saves without it.
    assert integration.id not in _views(db_session, owner, task_id)
    update_scheduled_task(
        db_session=db_session,
        task=get_scheduled_task(
            db_session=db_session, task_id=task_id, user_id=owner.id, lock=True
        ),
        integrations=[],
    )
    db_session.commit()

    integration.installation_policy = PluginInstallationPolicy.DEFAULT
    db_session.commit()
    assert _views(db_session, owner, task_id)[
        integration.id
    ].action_settings == ActionSettings(actions=allow)


def _notices(db_session: Session, owner: User, kind: NotificationType) -> list[str]:
    return [
        (notice.additional_data or {})["task_id"]
        for notice in db_session.scalars(
            select(Notification).where(
                Notification.user_id == owner.id, Notification.notif_type == kind
            )
        )
    ]


def test_task_integration_problems_name_each_case(
    db_session: Session, created: list[int], owner: User
) -> None:
    ok, disabled, lost, removed = (_mcp(db_session, created) for _ in range(4))
    signed_out = _mcp(db_session, created, auth_mode=INDIVIDUAL)
    org_key = _mcp(db_session, created, auth_mode=SHARED)
    sso = _mcp(
        db_session,
        created,
        auth_mode=INDIVIDUAL,
        auth_method=IntegrationAuthMethod.ONYX_LOGIN,
    )
    # A URL-pattern app with no saved key: chat cannot run it, so a run
    # does not need it.
    url_app, _ = make_app_integration(
        db_session,
        auth_mode=INDIVIDUAL,
        auth_method=IntegrationAuthMethod.API_KEY,
        header_template={"X-Api-Key": "{api_key}"},
    )
    created.append(url_app.id)
    give_access(db_session, [url_app], published=True)
    catalog = {view.id for view in list_task_integration_views(db_session, owner, None)}
    assert ok.id in catalog and signed_out.id not in catalog
    task_id = _create(
        db_session,
        owner,
        [
            _link(i, {})
            for i in (ok, signed_out, org_key, sso, url_app, disabled, lost, removed)
        ],
    )
    # A task that uses it shows it, so the owner can connect it or turn it off.
    view = _views(db_session, owner, task_id)[signed_out.id]
    assert view.enabled is True and view.status.state == "not_connected"

    disabled.enabled = False
    lost.installation_policy = PluginInstallationPolicy.NOT_AVAILABLE
    record_removed_task_integration__no_commit(db_session, removed.id, removed.name)
    delete_integration__no_commit(removed, db_session)
    db_session.commit()
    created.remove(removed.id)
    assert _notices(db_session, owner, REMOVED_NOTICE) == [str(task_id)]

    def problems() -> dict[str, TaskIntegrationProblem]:
        found = task_integration_problems(db_session, owner, [task_id])[task_id]
        return {problem.name: problem for problem in found}

    found = problems()
    assert {name: problem.kind for name, problem in found.items()} == {
        signed_out.name: TaskIntegrationProblemKind.NEEDS_SIGN_IN,
        sso.name: TaskIntegrationProblemKind.NEEDS_SIGN_IN,
        org_key.name: TaskIntegrationProblemKind.NEEDS_ADMIN,
        disabled.name: TaskIntegrationProblemKind.DISABLED,
        lost.name: TaskIntegrationProblemKind.NO_ACCESS,
        removed.name: TaskIntegrationProblemKind.REMOVED,
    }
    removed_id = found[removed.name].removed_id
    assert removed_id is not None
    remove_deleted_integration(db_session, owner, task_id, removed_id)
    assert removed.name not in problems()


@pytest.mark.parametrize(
    "auth_mode, detail",
    [(INDIVIDUAL, "Sign in to {}."), (SHARED, "Ask an admin to reconnect {}.")],
)
def test_a_run_skips_while_an_integration_needs_sign_in_and_notifies_once(
    db_session: Session,
    created: list[int],
    owner: User,
    auth_mode: IntegrationAuthMode,
    detail: str,
) -> None:
    integration = _mcp(db_session, created, auth_mode=auth_mode)
    task_id = _create(db_session, owner, [_link(integration, {})])
    insert = partial(insert_run, db_session=db_session, task_id=task_id)

    def run_once(notices: int = 1) -> None:
        run = insert(trigger_source=ScheduledTaskTriggerSource.MANUAL_RUN_NOW)
        db_session.commit()
        run_scheduled_task_logic(run.id)
        db_session.expire_all()
        run = get_run(db_session=db_session, run_id=run.id)
        assert (run.status, run.skip_reason, run.chat_session_id) == (
            ScheduledTaskRunStatus.SKIPPED,
            ScheduledTaskSkipReason.NEEDS_SIGN_IN,
            None,
        )
        assert run.error_detail == detail.format(integration.name)
        assert _notices(db_session, owner, SIGN_IN_NOTICE) == [str(task_id)] * notices

    run_once()
    run_once()
    # Fires that did not check the sign-in: one missed while a run was in
    # flight, and one that failed to dispatch.
    insert(
        trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
        status=ScheduledTaskRunStatus.SKIPPED,
        skip_reason=ScheduledTaskSkipReason.PRIOR_IN_FLIGHT,
    )
    failed = insert(trigger_source=ScheduledTaskTriggerSource.SCHEDULED)
    fail_queued_run__no_commit(
        db_session=db_session, run_id=failed.id, error_detail="Not started"
    )
    db_session.commit()
    run_once()
    # A run that passed the check and whose chat was deleted ends the outage.
    deleted_chat = insert(trigger_source=ScheduledTaskTriggerSource.SCHEDULED)
    mark_run_status(
        db_session=db_session,
        run_id=deleted_chat.id,
        status=ScheduledTaskRunStatus.CANCELLED,
        error_class=ScheduledTaskErrorClass.CHAT_DELETED,
    )
    db_session.commit()
    run_once(notices=2)
    # A run that passed the check and then hit the rate limit has no chat;
    # it ends the outage too.
    limited = insert(trigger_source=ScheduledTaskTriggerSource.SCHEDULED)
    mark_run_status(
        db_session=db_session,
        run_id=limited.id,
        status=ScheduledTaskRunStatus.FAILED,
        error_class=ScheduledTaskErrorClass.RATE_LIMITED,
    )
    db_session.commit()
    run_once(notices=3)


def test_a_run_gets_a_new_client_credentials_token_before_it_skips(
    db_session: Session, created: list[int], owner: User
) -> None:
    # The organization connection is gone, as after the service rejected it.
    integration, _ = make_mcp_integration(
        db_session,
        tools=("search",),
        auth_mode=SHARED,
        auth_method=IntegrationAuthMethod.CLIENT_CREDENTIALS,
        oauth_client=IntegrationOAuthClient(
            provider_mode=IntegrationOAuthProviderMode.MANUAL,
            token_url=TOKEN_URL,
            client_id="client-1",
            client_secret="secret-1",
            scopes=["mcp:tools"],
        ),
    )
    created.append(integration.id)
    give_access(db_session, [integration], published=True)
    task_id = _create(db_session, owner, [_link(integration, {})])
    endpoint = FakeTokenEndpoint()
    with patch("onyx.integrations.connections._send_token_request", endpoint.send):
        listed = task_integration_problems(db_session, owner, [task_id])[task_id]
        assert [problem.kind for problem in listed] == [
            TaskIntegrationProblemKind.NEEDS_ADMIN
        ]
        assert endpoint.requests == []

        assert task_integration_problems(
            db_session, owner, [task_id], acquire=True
        ) == {task_id: []}
        assert len(endpoint.requests) == 1


def test_an_integration_deleted_during_the_check_does_not_block_the_run(
    db_session: Session, created: list[int], owner: User
) -> None:
    integration = _mcp(db_session, created, auth_mode=INDIVIDUAL)
    task_id = _create(db_session, owner, [_link(integration, {})])
    read_statuses = craft.integration_statuses

    def delete_then_read(
        integrations: Collection[Integration], user: User | None, session: Session
    ) -> dict[int, IntegrationStatus]:
        with get_session_with_current_tenant() as other:
            row = get_integration_by_id(integration.id, other)
            assert row is not None
            record_removed_task_integration__no_commit(other, row.id, row.name)
            delete_integration__no_commit(row, other)
            other.commit()
        return read_statuses(integrations, user, session)

    with patch.object(craft, "integration_statuses", delete_then_read):
        found = task_integration_problems(db_session, owner, [task_id])[task_id]
    created.remove(integration.id)
    assert [problem.kind for problem in found] == [TaskIntegrationProblemKind.REMOVED]


def test_deleting_a_task_deletes_its_removed_integration_records(
    db_session: Session, created: list[int], owner: User
) -> None:
    integration = _mcp(db_session, created)
    task_id = _create(db_session, owner, [_link(integration, {})])
    record_removed_task_integration__no_commit(
        db_session, integration.id, integration.name
    )
    db_session.commit()

    def records() -> list[str]:
        return list(
            db_session.scalars(
                select(ScheduledTask__RemovedIntegration.integration_name).where(
                    ScheduledTask__RemovedIntegration.scheduled_task_id == task_id
                )
            )
        )

    assert records() == [integration.name]
    soft_delete_scheduled_task(db_session=db_session, task_id=task_id, user_id=owner.id)
    db_session.commit()
    assert records() == []
