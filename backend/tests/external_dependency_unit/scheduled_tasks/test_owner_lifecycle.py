"""Admin control of automations when an owner leaves: the admin
notification of a task that pauses because its owner cannot chat, the admin
pause and transfer, and the hand-over at user delete."""

from collections.abc import Generator
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from onyx.configs.constants import NotificationType
from onyx.db.enums import (
    ScheduledTaskRunStatus,
    ScheduledTaskStatus,
    ScheduledTaskTriggerSource,
)
from onyx.db.models import (
    Notification,
    ScheduledTask,
    ScheduledTaskRun,
    User,
)
from onyx.db.scheduled_task import (
    create_scheduled_task,
    insert_run,
    mark_run_status,
)
from onyx.db.users import delete_user_from_db__no_commit
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.models import ActionSettings
from onyx.integrations.policy import linked_integrations
from onyx.scheduled_tasks import operations
from onyx.scheduled_tasks.executor import run_scheduled_task_logic
from onyx.server.features.scheduled_tasks.models import TaskIntegrationProblemKind
from onyx.tools.models import IntegrationLinkConfiguration
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.integration_helpers import (
    delete_integrations,
    give_access,
    make_mcp_integration,
)


@pytest.fixture
def owner(make_test_user: MakeTestUser, tenant_context: None) -> User:  # noqa: ARG001
    return make_test_user("automation_owner")


@pytest.fixture
def new_owner(make_test_user: MakeTestUser, tenant_context: None) -> User:  # noqa: ARG001
    return make_test_user("automation_new_owner")


@pytest.fixture
def admin(make_test_user: MakeTestUser, tenant_context: None) -> User:  # noqa: ARG001
    return make_test_user("automation_admin", is_admin=True)


@pytest.fixture
def integration_ids(db_session: Session) -> Generator[list[int], None, None]:
    ids: list[int] = []
    try:
        yield ids
    finally:
        delete_integrations(db_session, ids)


def _task(
    db_session: Session,
    owner: User,
    integrations: list[IntegrationLinkConfiguration] | None = None,
) -> ScheduledTask:
    task = create_scheduled_task(
        db_session=db_session,
        user_id=owner.id,
        name=f"Digest {uuid4().hex[:6]}",
        prompt="Summarize my day",
        rrule="DTSTART:20260101T000000\nRRULE:FREQ=DAILY;BYHOUR=9;BYMINUTE=0",
        timezone="UTC",
        editor_mode="advanced",
        integrations=integrations,
    )
    db_session.commit()
    return task


def _notifications(
    db_session: Session, user: User, notif_type: NotificationType
) -> list[Notification]:
    return list(
        db_session.scalars(
            select(Notification).where(
                Notification.user_id == user.id, Notification.notif_type == notif_type
            )
        )
    )


def test_a_task_paused_because_its_owner_cannot_chat_notifies_the_admins(
    db_session: Session, owner: User, admin: User
) -> None:
    task = _task(db_session, owner)
    run = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
    )
    owner.is_active = False
    db_session.commit()

    run_scheduled_task_logic(run.id)

    db_session.expire_all()
    assert task.status == ScheduledTaskStatus.PAUSED
    notices = _notifications(
        db_session, admin, NotificationType.SCHEDULED_TASK_OWNER_CANNOT_CHAT
    )
    assert [n.additional_data for n in notices] == [
        {"task_id": str(task.id), "link": "/admin/automations"}
    ]
    assert owner.email in notices[0].title

    # A run of the paused task (Run once) does not notify the admins again.
    again = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.MANUAL_RUN_NOW,
    )
    db_session.commit()
    run_scheduled_task_logic(again.id)
    db_session.expire_all()
    assert (
        len(
            _notifications(
                db_session, admin, NotificationType.SCHEDULED_TASK_OWNER_CANNOT_CHAT
            )
        )
        == 1
    )


def test_the_admin_list_names_the_owner_of_each_task(
    db_session: Session, owner: User
) -> None:
    task = _task(db_session, owner)
    owner.is_active = False
    db_session.commit()

    listed = {item.id: item for item in operations.list_tasks_of_all_owners(db_session)}

    item = listed[str(task.id)]
    assert (item.owner_id, item.owner_email, item.owner_is_active) == (
        str(owner.id),
        owner.email,
        False,
    )


def test_an_admin_pause_stops_the_fires(db_session: Session, owner: User) -> None:
    task = _task(db_session, owner)
    assert task.next_run_at is not None

    paused = operations.pause_task_as_admin(db_session, task.id)

    assert paused.status == ScheduledTaskStatus.PAUSED
    db_session.expire_all()
    assert task.status == ScheduledTaskStatus.PAUSED
    assert task.next_run_at is None
    assert task.user_id == owner.id


def test_a_transfer_gives_the_task_only_the_access_of_the_new_owner(
    db_session: Session,
    owner: User,
    new_owner: User,
    integration_ids: list[int],
) -> None:
    integration, _ = make_mcp_integration(
        db_session,
        server_url=f"https://private-{uuid4().hex[:8]}.example.com/mcp",
        name=f"private-{uuid4().hex[:8]}",
    )
    integration_ids.append(integration.id)
    give_access(db_session, [integration], for_everyone=False, owner_user_id=owner.id)
    db_session.commit()
    task = _task(
        db_session,
        owner,
        integrations=[
            IntegrationLinkConfiguration(
                integration_id=integration.id, action_settings=ActionSettings()
            )
        ],
    )
    run = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
    )
    mark_run_status(
        db_session=db_session, run_id=run.id, status=ScheduledTaskRunStatus.SUCCEEDED
    )
    db_session.commit()
    assert run.version > (run.viewed_revision or 0)

    result = operations.transfer_task(db_session, task.id, new_owner.id)

    assert result.owner_id == str(new_owner.id)
    assert result.status == ScheduledTaskStatus.ACTIVE
    # The link stays, as a problem that the new owner sees in the task form.
    assert [(p.integration_id, p.kind) for p in result.integration_problems] == [
        (integration.id, TaskIntegrationProblemKind.NO_ACCESS)
    ]
    # A run of the new owner does not get the integration.
    assert (
        linked_integrations(
            db_session,
            new_owner.id,
            {integration.id: ActionSettings()},
            all_turned_on=False,
            task_link=True,
        )
        == {}
    )
    db_session.expire_all()
    assert task.user_id == new_owner.id
    stored = db_session.get(ScheduledTaskRun, run.id)
    assert stored is not None and stored.viewed_revision == stored.version
    assert [
        n.additional_data
        for n in _notifications(
            db_session, new_owner, NotificationType.SCHEDULED_TASK_TRANSFERRED
        )
    ] == [{"task_id": str(task.id), "link": f"/app/automations/{task.id}"}]


def test_a_transfer_needs_a_different_active_user(
    db_session: Session, owner: User, new_owner: User
) -> None:
    task = _task(db_session, owner)

    with pytest.raises(OnyxError) as same:
        operations.transfer_task(db_session, task.id, owner.id)
    assert same.value.error_code == OnyxErrorCode.INVALID_INPUT

    new_owner.is_active = False
    db_session.commit()
    with pytest.raises(OnyxError) as inactive:
        operations.transfer_task(db_session, task.id, new_owner.id)
    assert inactive.value.error_code == OnyxErrorCode.INVALID_INPUT

    db_session.rollback()
    db_session.expire_all()
    assert task.user_id == owner.id


def test_a_deleted_user_hands_the_tasks_to_the_admin_paused(
    db_session: Session,
    make_test_user: MakeTestUser,
    admin: User,
) -> None:
    leaving = make_test_user("automation_leaving")
    task = _task(db_session, leaving)
    task_id = task.id
    leaving.is_active = False
    db_session.commit()

    delete_user_from_db__no_commit(leaving, db_session, automations_to_user_id=admin.id)
    db_session.commit()

    db_session.expire_all()
    kept = db_session.get(ScheduledTask, task_id)
    assert kept is not None
    assert kept.user_id == admin.id
    assert kept.status == ScheduledTaskStatus.PAUSED
    assert kept.next_run_at is None
    titles = [
        n.title
        for n in _notifications(
            db_session, admin, NotificationType.SCHEDULED_TASK_TRANSFERRED
        )
    ]
    assert titles == [
        f'Automation "{kept.name}" of deleted user {leaving.email} is now yours. '
        "It is paused."
    ]
    db_session.execute(delete(ScheduledTask).where(ScheduledTask.id == task_id))
    db_session.commit()


def test_a_deleted_user_with_no_new_owner_takes_the_tasks_along(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    leaving = make_test_user("automation_leaving_alone")
    task_id = _task(db_session, leaving).id
    leaving.is_active = False
    db_session.commit()

    delete_user_from_db__no_commit(leaving, db_session)
    db_session.commit()

    db_session.expire_all()
    assert db_session.get(ScheduledTask, task_id) is None
