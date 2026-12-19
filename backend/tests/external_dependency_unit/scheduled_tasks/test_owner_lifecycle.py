"""Admin control of automations when an owner leaves: the admin
notification of a task that pauses because its owner cannot chat, the admin
pause and transfer, and the hand-over at user delete."""

from collections.abc import Generator
from datetime import datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from onyx.agents.models import RunStatus
from onyx.configs.constants import DEFAULT_PERSONA_ID, MessageType, NotificationType
from onyx.db.chat import create_chat_session
from onyx.db.enums import (
    ScheduledTaskErrorClass,
    ScheduledTaskRunStatus,
    ScheduledTaskStatus,
    ScheduledTaskTriggerSource,
)
from onyx.db.models import (
    ChatMessage,
    ChatSession,
    Notification,
    ScheduledTask,
    ScheduledTaskRun,
    User,
)
from onyx.db.scheduled_task import (
    create_scheduled_task,
    insert_run,
    mark_run_status,
    notify_admins_of_owner_cannot_chat__no_commit,
    resume_needs_integration_run__no_commit,
    unread_run_counts_for_user,
)
from onyx.db.users import delete_user_from_db__no_commit
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.models import ActionSettings
from onyx.integrations.policy import linked_integrations
from onyx.scheduled_tasks import executor, operations
from onyx.scheduled_tasks.executor import run_scheduled_task_logic
from onyx.server.features.scheduled_tasks.api import list_task_runs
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


def _run_in_chat(
    db_session: Session,
    task: ScheduledTask,
    trigger_source: ScheduledTaskTriggerSource,
    status: ScheduledTaskRunStatus,
) -> ScheduledTaskRun:
    run = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=trigger_source,
        status=status,
    )
    run.chat_session_id = create_chat_session(
        db_session,
        description=task.name,
        user_id=task.user_id,
        persona_id=DEFAULT_PERSONA_ID,
    ).id
    db_session.commit()
    return run


@pytest.fixture
def parked_runs_cancelled(monkeypatch: pytest.MonkeyPatch) -> list[set[UUID]]:
    """The runs of each call that cancels runs that wait for approval. The
    cancel itself has its own tests (test_chat_runs.py)."""
    calls: list[set[UUID]] = []

    def record(
        _db_session: Session,
        _tenant_id: str,
        runs: list[ScheduledTaskRun],
        *_args: object,
    ) -> None:
        calls.append({run.id for run in runs})

    monkeypatch.setattr(operations, "cancel_parked_runs__no_commit", record)
    return calls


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

    # A later pause shows the alert again, also after an admin dismissed it.
    notices[0].dismissed = True
    task.status = ScheduledTaskStatus.ACTIVE
    later = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
    )
    db_session.commit()
    run_scheduled_task_logic(later.id)
    db_session.expire_all()
    [notice] = _notifications(
        db_session, admin, NotificationType.SCHEDULED_TASK_OWNER_CANNOT_CHAT
    )
    assert not notice.dismissed


def test_the_admin_list_names_the_owner_of_each_task(
    db_session: Session, owner: User
) -> None:
    task = _task(db_session, owner)
    run = _run_in_chat(
        db_session,
        task,
        ScheduledTaskTriggerSource.SCHEDULED,
        ScheduledTaskRunStatus.RUNNING,
    )
    mark_run_status(
        db_session=db_session,
        run_id=run.id,
        status=ScheduledTaskRunStatus.SUCCEEDED,
        summary="Quote from the private chat of the owner",
    )
    owner.is_active = False
    db_session.commit()

    listed = {item.id: item for item in operations.list_tasks_of_all_owners(db_session)}

    item = listed[str(task.id)]
    assert (item.owner_id, item.owner_email, item.owner_is_active) == (
        str(owner.id),
        owner.email,
        False,
    )
    # The admin sees the status of the last run, not the owner's chat.
    assert item.last_run is not None
    assert item.last_run.status == ScheduledTaskRunStatus.SUCCEEDED
    assert item.last_run.chat_session_id is None
    assert item.last_run.summary is None
    paused = operations.pause_task_as_admin(db_session, task.id)
    assert paused.last_run is not None and paused.last_run.summary is None


def test_an_admin_pause_stops_the_fires(db_session: Session, owner: User) -> None:
    task = _task(db_session, owner)
    assert task.next_run_at is not None

    paused = operations.pause_task_as_admin(db_session, task.id)

    assert paused.status == ScheduledTaskStatus.PAUSED
    db_session.expire_all()
    assert task.status == ScheduledTaskStatus.PAUSED
    assert task.next_run_at is None
    assert task.user_id == owner.id


def test_an_admin_pause_cancels_the_scheduled_runs_that_wait_for_approval(
    db_session: Session,
    owner: User,
    parked_runs_cancelled: list[set[UUID]],
) -> None:
    task = _task(db_session, owner)
    parked = _run_in_chat(
        db_session,
        task,
        ScheduledTaskTriggerSource.SCHEDULED,
        ScheduledTaskRunStatus.AWAITING_APPROVAL,
    )
    # As the owner's pause does, a pause leaves a Run once run alone.
    _run_in_chat(
        db_session,
        task,
        ScheduledTaskTriggerSource.MANUAL_RUN_NOW,
        ScheduledTaskRunStatus.AWAITING_APPROVAL,
    )

    operations.pause_task_as_admin(db_session, task.id)

    assert parked_runs_cancelled == [{parked.id}]


def test_a_transfer_ends_the_runs_of_the_earlier_owner(
    db_session: Session,
    owner: User,
    new_owner: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The stop of a response has its own tests (test_chat_runs.py).
    stopped: list[int] = []
    monkeypatch.setattr(
        "onyx.scheduled_tasks.cancel.stop_response",
        lambda _cache, _tenant_id, response_id, **_: stopped.append(response_id),
    )
    task = _task(db_session, owner)
    finished = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
    )
    mark_run_status(
        db_session=db_session,
        run_id=finished.id,
        status=ScheduledTaskRunStatus.SUCCEEDED,
        summary="Quote from the private chat of the earlier owner",
    )
    queued = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.MANUAL_RUN_NOW,
    )
    db_session.commit()

    def respond(run: ScheduledTaskRun, status: RunStatus) -> ChatMessage:
        assert run.chat_session_id is not None
        prompt = ChatMessage(
            chat_session_id=run.chat_session_id,
            message=task.prompt,
            token_count=3,
            message_type=MessageType.USER,
        )
        db_session.add(prompt)
        db_session.flush()
        response = ChatMessage(
            chat_session_id=run.chat_session_id,
            parent_message_id=prompt.id,
            message="",
            token_count=0,
            message_type=MessageType.ASSISTANT,
            response_status=status,
        )
        db_session.add(response)
        db_session.flush()
        return response

    running = _run_in_chat(
        db_session,
        task,
        ScheduledTaskTriggerSource.MANUAL_RUN_NOW,
        ScheduledTaskRunStatus.RUNNING,
    )
    response = respond(running, RunStatus.RUNNING)
    parked = _run_in_chat(
        db_session,
        task,
        ScheduledTaskTriggerSource.SCHEDULED,
        ScheduledTaskRunStatus.AWAITING_APPROVAL,
    )
    parked_response = respond(parked, RunStatus.SUSPENDED)
    needs_sign_in = _run_in_chat(
        db_session,
        task,
        ScheduledTaskTriggerSource.SCHEDULED,
        ScheduledTaskRunStatus.FAILED,
    )
    needs_sign_in.error_class = ScheduledTaskErrorClass.NEEDS_INTEGRATION
    db_session.commit()
    assert needs_sign_in.chat_session_id is not None

    operations.transfer_task(db_session, task.id, new_owner.id)

    db_session.expire_all()
    # The queued run does not start with the access of the new owner.
    assert queued.status == ScheduledTaskRunStatus.CANCELLED
    # The new owner cannot open the earlier chats, so no summary quotes them.
    assert finished.summary is None
    # A run that started runs with the access of the earlier owner, in their
    # chat, so it stops. A run that waits for approval in that chat ends too.
    assert sorted(stopped) == sorted([response.id, parked_response.id])
    # A Connect answer of the earlier owner does not start the run again.
    resume_needs_integration_run__no_commit(
        db_session, needs_sign_in.chat_session_id, owner
    )
    db_session.flush()
    assert needs_sign_in.status == ScheduledTaskRunStatus.FAILED
    db_session.rollback()

    # The run history of the new owner does not open the earlier chats.
    history = {
        run.id: run
        for run in list_task_runs(
            task.id,
            cursor=None,
            limit=50,
            unviewed=False,
            user=new_owner,
            db_session=db_session,
        ).items
    }
    for earlier in (running, needs_sign_in):
        assert history[str(earlier.id)].chat_session_id is None
        assert history[str(earlier.id)].earlier_owner_chat
    assert not history[str(queued.id)].earlier_owner_chat

    # A run of the earlier owner that ends after the transfer shows no
    # summary of its chat and is no unviewed result for the new owner.
    mark_run_status(
        db_session=db_session,
        run_id=running.id,
        status=ScheduledTaskRunStatus.SUCCEEDED,
        summary="Quote from the private chat of the earlier owner",
    )
    db_session.commit()
    ended = next(
        run
        for run in list_task_runs(
            task.id,
            cursor=None,
            limit=50,
            unviewed=False,
            user=new_owner,
            db_session=db_session,
        ).items
        if run.id == str(running.id)
    )
    assert ended.summary is None
    [listed] = [
        item
        for item in operations.list_tasks(db_session, new_owner)
        if item.id == str(task.id)
    ]
    assert listed.last_run is not None and listed.last_run.earlier_owner_chat
    assert listed.last_run.summary is None
    assert task.id not in unread_run_counts_for_user(
        db_session=db_session, user_id=new_owner.id
    )
    assert (
        list_task_runs(
            task.id,
            cursor=None,
            limit=50,
            unviewed=True,
            user=new_owner,
            db_session=db_session,
        ).items
        == []
    )

    # A chat that the earlier owner deletes does not come back as openable.
    db_session.execute(
        delete(ChatSession).where(ChatSession.id == needs_sign_in.chat_session_id)
    )
    db_session.commit()
    deleted = next(
        run
        for run in list_task_runs(
            task.id,
            cursor=None,
            limit=50,
            unviewed=False,
            user=new_owner,
            db_session=db_session,
        ).items
        if run.id == str(needs_sign_in.id)
    )
    assert deleted.chat_session_id is None
    assert not deleted.earlier_owner_chat


def test_a_deleted_chat_of_the_earlier_owner_shows_no_summary_and_no_result(
    db_session: Session, owner: User, new_owner: User
) -> None:
    task = _task(db_session, owner)
    run = _run_in_chat(
        db_session,
        task,
        ScheduledTaskTriggerSource.SCHEDULED,
        ScheduledTaskRunStatus.SUCCEEDED,
    )
    operations.transfer_task(db_session, task.id, new_owner.id)
    # The response of the earlier owner ends after the transfer and writes
    # the summary again; then the earlier owner deletes the chat.
    mark_run_status(
        db_session=db_session,
        run_id=run.id,
        status=ScheduledTaskRunStatus.SUCCEEDED,
        summary="Quote from the private chat of the earlier owner",
    )
    db_session.execute(delete(ChatSession).where(ChatSession.id == run.chat_session_id))
    db_session.commit()

    [listed] = list_task_runs(
        task.id,
        cursor=None,
        limit=50,
        unviewed=False,
        user=new_owner,
        db_session=db_session,
    ).items
    assert listed.summary is None
    detail = operations.get_task(db_session, new_owner, task.id)
    assert detail.last_run is not None and detail.last_run.summary is None
    assert task.id not in unread_run_counts_for_user(
        db_session=db_session, user_id=new_owner.id
    )

    # A failure that never made a chat is still an unviewed result.
    failed = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
    )
    mark_run_status(
        db_session=db_session,
        run_id=failed.id,
        status=ScheduledTaskRunStatus.FAILED,
        error_class=ScheduledTaskErrorClass.AGENT_EXCEPTION,
        error_detail="boom",
    )
    db_session.commit()
    assert (
        unread_run_counts_for_user(db_session=db_session, user_id=new_owner.id)[task.id]
        == 1
    )


def test_a_run_whose_chat_the_owner_deleted_shows_as_viewed(
    db_session: Session, owner: User
) -> None:
    """ "Mark all viewed" reads only the unviewed runs, which exclude a run
    with a deleted chat. So the history must not show that run as unviewed,
    or its mark can never clear."""
    task = _task(db_session, owner)
    run = _run_in_chat(
        db_session,
        task,
        ScheduledTaskTriggerSource.SCHEDULED,
        ScheduledTaskRunStatus.RUNNING,
    )
    mark_run_status(
        db_session=db_session,
        run_id=run.id,
        status=ScheduledTaskRunStatus.SUCCEEDED,
        summary="Done",
    )
    db_session.execute(delete(ChatSession).where(ChatSession.id == run.chat_session_id))
    failed = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
    )
    mark_run_status(
        db_session=db_session,
        run_id=failed.id,
        status=ScheduledTaskRunStatus.FAILED,
        error_class=ScheduledTaskErrorClass.AGENT_EXCEPTION,
        error_detail="boom",
    )
    db_session.commit()

    history = {
        item.id: item
        for item in list_task_runs(
            task.id,
            cursor=None,
            limit=50,
            unviewed=False,
            user=owner,
            db_session=db_session,
        ).items
    }
    deleted = history[str(run.id)]
    assert deleted.chat_session_id is None and deleted.summary is None
    assert deleted.viewed_revision == deleted.revision
    # A failure that never made a chat stays unviewed.
    assert history[str(failed.id)].viewed_revision != history[str(failed.id)].revision
    assert (
        unread_run_counts_for_user(db_session=db_session, user_id=owner.id)[task.id]
        == 1
    )


def test_a_task_response_compares_the_run_chat_with_the_requester(
    db_session: Session, owner: User, new_owner: User
) -> None:
    task = _task(db_session, owner)
    operations.transfer_task(db_session, task.id, new_owner.id)
    run = _run_in_chat(
        db_session,
        task,
        ScheduledTaskTriggerSource.SCHEDULED,
        ScheduledTaskRunStatus.SUCCEEDED,
    )
    run.summary = "Quote from the private chat of the new owner"
    db_session.commit()

    # The earlier owner's update response is built after its commit, when a
    # transfer and a run of the new owner can already be in.
    last_run = operations._detail(db_session, task, owner.id).last_run
    assert last_run is not None
    assert last_run.chat_session_id is None
    assert last_run.summary is None


def test_a_reused_notification_gets_the_new_title(
    db_session: Session, owner: User, new_owner: User, admin: User
) -> None:
    task = _task(db_session, owner)
    operations.transfer_task(db_session, task.id, new_owner.id)
    operations.transfer_task(db_session, task.id, owner.id)
    task.name = "Renamed digest"
    db_session.commit()
    operations.transfer_task(db_session, task.id, new_owner.id)
    db_session.expire_all()
    [transferred] = _notifications(
        db_session, new_owner, NotificationType.SCHEDULED_TASK_TRANSFERRED
    )
    assert "Renamed digest" in transferred.title

    notify_admins_of_owner_cannot_chat__no_commit(db_session, task)
    db_session.commit()
    operations.transfer_task(db_session, task.id, owner.id)
    db_session.refresh(task)
    notify_admins_of_owner_cannot_chat__no_commit(db_session, task)
    db_session.commit()
    db_session.expire_all()
    [alert] = _notifications(
        db_session, admin, NotificationType.SCHEDULED_TASK_OWNER_CANNOT_CHAT
    )
    assert owner.email in alert.title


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


def test_a_run_that_starts_as_its_task_transfers_does_not_run(
    db_session: Session,
    owner: User,
    new_owner: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The transfer finds no response to stop: the run made its chat but
    not its turn yet. The executor checks the owner again before the turn."""
    task = _task(db_session, owner)
    run = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.MANUAL_RUN_NOW,
    )
    db_session.commit()
    start_run = executor._start_run

    def start_then_transfer(run_id: UUID, fire_at: datetime | None = None) -> object:
        started = start_run(run_id, fire_at)
        operations.transfer_task(db_session, task.id, new_owner.id)
        return started

    turns: list[object] = []
    monkeypatch.setattr(executor, "_start_run", start_then_transfer)
    monkeypatch.setattr(
        executor, "run_chat_turn", lambda **kwargs: turns.append(kwargs)
    )

    executor.run_scheduled_task_logic(run.id)

    assert turns == []
    db_session.expire_all()
    assert run.status == ScheduledTaskRunStatus.CANCELLED
    assert run.error_detail == (
        "The automation was transferred to another owner before the run started"
    )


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
    completed = _task(db_session, leaving)
    completed.status = ScheduledTaskStatus.COMPLETED
    completed.next_run_at = None
    completed_id = completed.id
    queued_id = insert_run(
        db_session=db_session,
        task_id=task_id,
        trigger_source=ScheduledTaskTriggerSource.MANUAL_RUN_NOW,
    ).id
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
    # A queued Run once of the deleted user does not run as the admin.
    queued = db_session.get(ScheduledTaskRun, queued_id)
    assert queued is not None and queued.status == ScheduledTaskRunStatus.CANCELLED
    titles = [
        n.title
        for n in _notifications(
            db_session, admin, NotificationType.SCHEDULED_TASK_TRANSFERRED
        )
    ]
    kept_completed = db_session.get(ScheduledTask, completed_id)
    assert kept_completed is not None
    # A completed automation stays completed, and its notice does not say
    # that it is paused.
    assert kept_completed.status == ScheduledTaskStatus.COMPLETED
    assert sorted(titles) == sorted(
        [
            f'Automation "{kept.name}" of deleted user {leaving.email} is now '
            "yours. It is paused.",
            f'Automation "{kept_completed.name}" of deleted user {leaving.email} '
            "is now yours.",
        ]
    )
    db_session.execute(
        delete(ScheduledTask).where(ScheduledTask.id.in_([task_id, completed_id]))
    )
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
