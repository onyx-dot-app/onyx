"""Scheduled runs on the chat engine: the run follows its chat response, a
fire replaces a run that waits for approval, and the task's integrations
apply only while the run is in flight."""

import threading
import time
from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import PropertyMock, patch
from uuid import UUID, uuid4

import pytest
from fastapi import Request
from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from onyx.agents.models import (
    ExecutionStatus,
    InputSource,
    RunFailure,
    RunFailureKind,
    RunStatus,
)
from onyx.agents.tools import ToolInvocation
from onyx.background.celery.tasks.scheduled_tasks.tasks import (
    _APPROVAL_WAIT_ENDED,
    NO_RESPONSE_OLDER_THAN,
    _sync_chat_runs,
    cleanup_stuck_scheduled_runs,
    dispatch_due_scheduled_tasks,
    run_scheduled_task,
)
from onyx.cache.factory import get_cache_backend
from onyx.chat.execution import chat_turn_work
from onyx.chat.mention_models import IntegrationMention, Mention, SkillMention
from onyx.chat.presentation import overall_stop
from onyx.chat.run_store import _owner_key, _stop_key
from onyx.configs.constants import (
    DEFAULT_PERSONA_ID,
    MessageType,
    NotificationType,
    OnyxCeleryPriority,
    OnyxCeleryQueues,
    OnyxCeleryTask,
)
from onyx.configs.sandbox_configs import SCHEDULED_RUN_QUEUE_RESIDENCY_SECONDS
from onyx.db.chat import (
    create_chat_session,
    delete_chat_session,
    get_chat_sessions_by_user,
)
from onyx.db.chat_connections import follow_up_due, offer_apps__no_commit
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    ApprovalDecision,
    IntegrationActionPolicyValue,
    IntegrationAuthMethod,
    IntegrationAuthMode,
    LinkValue,
    PluginInstallationPolicy,
    QuestionOutcome,
    ScheduledTaskErrorClass,
    ScheduledTaskRunStatus,
    ScheduledTaskSkipReason,
    ScheduledTaskStatus,
    ScheduledTaskTriggerSource,
)
from onyx.db.models import (
    AcceptedChatInput,
    ApprovalRequest,
    ChatMessage,
    ChatResponseItem,
    ChatSession,
    Integration,
    IntegrationActionPolicy,
    Notification,
    QuestionRequest,
    ScheduledTask,
    ScheduledTaskRun,
    StoredToolResult,
    User,
)
from onyx.db.models import ToolCall as ToolCallRow
from onyx.db.question_request import (
    create_question_request__no_commit,
    resolve_question_requests__no_commit,
)
from onyx.db.scheduled_task import (
    ANSWER_RESUME_GRACE,
    FAILED_RUNS_BEFORE_PAUSE,
    create_scheduled_task,
    get_run,
    get_scheduled_task,
    has_in_flight_run_for_task,
    insert_run,
    latest_runs_for_tasks,
    list_chat_runs_in_flight,
    lock_task_of_run,
    mark_run_status,
    pause_scheduled_task__no_commit,
    resume_needs_integration_run__no_commit,
    soft_delete_scheduled_task,
    sync_chat_run__no_commit,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.access import mentionable_integrations
from onyx.integrations.connection_models import ConnectionSecret
from onyx.integrations.models import (
    ActionSettings,
    DirectoryEntry,
    DirectoryState,
    EffectivePolicy,
)
from onyx.integrations.policy import (
    chat_integrations,
    chat_session_integrations,
    resolve_chat_action_policies,
)
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.models import (
    AssistantMessage,
    GenerationRequest,
    TextContent,
    ToolCall,
    ToolResultMessage,
)
from onyx.scheduled_tasks import operations
from onyx.scheduled_tasks.cancel import cancel_parked_runs__no_commit
from onyx.scheduled_tasks.enqueue import FIRE_AT_HEADER, send_scheduled_run
from onyx.scheduled_tasks.executor import _fail, _start_run, run_scheduled_task_logic
from onyx.scheduled_tasks.models import TaskUpdate
from onyx.server.query_and_chat.chat_backend import answer_questions
from onyx.server.query_and_chat.models import (
    ChatQuestionAnswersRequest,
    SendMessageRequest,
)
from onyx.server.query_and_chat.streaming_models import APPROVAL_EXPIRED
from onyx.tools.models import IntegrationLinkConfiguration
from onyx.tools.tool_implementations.connectors.connector_tools import (
    ConnectorTurn,
    _open_offer,
)
from onyx.tools.tool_implementations.question.models import (
    CONNECT_QUESTION_ID,
    CONNECTED_LABEL,
    NOT_CONNECTED_LABEL,
    ConnectTarget,
    ToolQuestion,
    ToolQuestionAnswer,
    ToolQuestionOption,
)
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.chat.test_wait_agent import ScriptedLLM
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.integration_helpers import (
    delete_integrations,
    give_access,
    make_mcp_integration,
    stored_action_id,
)
from tests.external_dependency_unit.integrations.conftest import add_connection


@pytest.fixture
def owner(
    make_test_user: MakeTestUser,
    tenant_context: None,  # noqa: ARG001
) -> User:
    return make_test_user("scheduled_chat_owner")


@pytest.fixture
def cleanup(db_session: Session, owner: User) -> Generator[list[int], None, None]:
    integration_ids: list[int] = []
    try:
        yield integration_ids
    finally:
        db_session.rollback()
        db_session.execute(
            delete(ScheduledTask).where(ScheduledTask.user_id == owner.id)
        )
        db_session.execute(delete(Notification).where(Notification.user_id == owner.id))
        db_session.commit()
        delete_integrations(db_session, integration_ids)


@pytest.fixture
def nothing_signed_in() -> Generator[None, None, None]:
    """The made-up integrations of the test's cards do not work for the
    owner, whatever integrations the database holds."""
    with patch("onyx.db.scheduled_task.signed_in", return_value=False):
        yield


def _task(
    db_session: Session,
    owner: User,
    *,
    due: bool = False,
    integrations: list[IntegrationLinkConfiguration] | None = None,
) -> ScheduledTask:
    task = create_scheduled_task(
        db_session=db_session,
        user_id=owner.id,
        name="Daily digest",
        prompt="Summarize my day",
        rrule="DTSTART:20260101T000000\nRRULE:FREQ=DAILY;BYHOUR=9;BYMINUTE=0",
        timezone="UTC",
        editor_mode="advanced",
        integrations=integrations,
    )
    if due:
        task.next_run_at = datetime.now(timezone.utc) - timedelta(seconds=5)
    db_session.commit()
    return task


def _run_with_response(
    db_session: Session,
    task: ScheduledTask,
    response_status: RunStatus,
    *,
    message: str = "",
    failure: RunFailure | None = None,
) -> tuple[ScheduledTaskRun, ChatMessage]:
    """A RUNNING run whose chat has the task prompt and one response. A
    suspended response waits for an approval, as one in a real chat does."""
    chat = create_chat_session(
        db_session,
        description=task.name,
        user_id=task.user_id,
        persona_id=DEFAULT_PERSONA_ID,
    )
    prompt = ChatMessage(
        chat_session_id=chat.id,
        message=task.prompt,
        token_count=3,
        message_type=MessageType.USER,
    )
    db_session.add(prompt)
    db_session.flush()
    response = ChatMessage(
        chat_session_id=chat.id,
        parent_message_id=prompt.id,
        message=message,
        token_count=3,
        message_type=MessageType.ASSISTANT,
        response_status=response_status,
        response_failure=failure,
    )
    db_session.add(response)
    if response_status == RunStatus.SUSPENDED:
        db_session.flush()
        # Old enough that the approval expiry does not count it as recent.
        _approval_request(
            db_session, response, datetime(2000, 1, 1, tzinfo=timezone.utc)
        )
    run = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
    )
    mark_run_status(
        db_session=db_session,
        run_id=run.id,
        status=ScheduledTaskRunStatus.RUNNING,
        chat_session_id=chat.id,
    )
    db_session.commit()
    return run, response


def _notifications(db_session: Session, owner: User) -> list[NotificationType]:
    return [notif_type for notif_type, _ in _notification_links(db_session, owner)]


def _open_notifications(db_session: Session, owner: User) -> list[str]:
    """The run ids of the owner's notifications that are not dismissed."""
    return [
        (notification.additional_data or {})["run_id"]
        for notification in db_session.scalars(
            select(Notification).where(
                Notification.user_id == owner.id,
                Notification.dismissed.is_(False),
            )
        )
    ]


def _approval_request(
    db_session: Session, response: ChatMessage, created_at: datetime
) -> None:
    db_session.add(
        ApprovalRequest(
            chat_session_id=response.chat_session_id,
            chat_message_id=response.id,
            builtin_action="onyx:send_email",
            tool_call_id=f"call-{uuid4().hex}",
            tool_name="send_email",
            display_name="Send email",
            arguments={},
            created_at=created_at,
        )
    )


def _connect_card(
    db_session: Session,
    response: ChatMessage,
    name: str = "Linear",
    *,
    integration_id: int = 1,
    proactive: bool = False,
    outcome: QuestionOutcome | None = None,
    answer: str | None = None,
) -> UUID:
    """The response showed a connect card for an app named `name`, which
    ended with `outcome` and the option `answer` when they are given."""
    request_id = uuid4()
    create_question_request__no_commit(
        db_session,
        question_request_id=request_id,
        chat_session_id=response.chat_session_id,
        chat_message_id=response.id,
        tool_call_id=f"call-{uuid4().hex}",
        questions=[
            ToolQuestion(
                id=CONNECT_QUESTION_ID,
                header="Connect",
                question=f"Connect {name}?",
                options=[
                    ToolQuestionOption(label=CONNECTED_LABEL, description=""),
                    ToolQuestionOption(label=NOT_CONNECTED_LABEL, description=""),
                ],
                connect=ConnectTarget(
                    integration_id=integration_id, name=name, proactive=proactive
                ),
            ).model_dump(mode="json")
        ],
    )
    if outcome is not None:
        resolve_question_requests__no_commit(
            db_session,
            outcome,
            question_request_ids=[request_id],
            answers=[{"question_id": CONNECT_QUESTION_ID, "option_labels": [answer]}]
            if answer is not None
            else None,
        )
    return request_id


def _subagent_response(db_session: Session, response: ChatMessage) -> ChatMessage:
    """A response of a subagent that a call of `response` started, in the
    subagent's own chat, as production stores it."""
    call = ToolCallRow(
        chat_session_id=response.chat_session_id,
        parent_chat_message_id=response.id,
        turn_number=0,
        tool_call_id=f"call-{uuid4().hex}",
        tool_call_arguments={},
        tool_call_tokens=0,
        result=StoredToolResult(
            tool_call_id="spawn", tool_name="spawn_agent", content=""
        ),
    )
    db_session.add(call)
    root = db_session.get_one(ChatSession, response.chat_session_id)
    child_chat = ChatSession(
        id=uuid4(),
        spawned_by_message_id=response.id,
        user_id=root.user_id,
        persona_id=root.persona_id,
        description="",
    )
    db_session.add(child_chat)
    db_session.flush()
    question = ChatMessage(
        chat_session_id=child_chat.id,
        message="Find the issues",
        token_count=3,
        message_type=MessageType.USER,
        invoking_tool_call_id=call.id,
    )
    db_session.add(question)
    db_session.flush()
    child = ChatMessage(
        chat_session_id=child_chat.id,
        parent_message_id=question.id,
        message="",
        token_count=3,
        message_type=MessageType.ASSISTANT,
        response_status=RunStatus.COMPLETE,
    )
    db_session.add(child)
    db_session.flush()
    return child


def _broken_task(
    db_session: Session,
    owner: User,
    cleanup: list[int],
    *,
    due: bool = False,
) -> tuple[ScheduledTask, Integration]:
    """A task that links an integration with the owner's own key, which the
    owner has not saved."""
    integration, _ = make_mcp_integration(
        db_session,
        server_url=f"https://keyed-{uuid4().hex[:8]}.example.com/mcp",
        name=f"keyed-{uuid4().hex[:8]}",
        tools=("search",),
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.API_KEY,
        header_template={"X-Api-Key": "{api_key}"},
    )
    cleanup.append(integration.id)
    give_access(db_session, [integration])
    task = _task(
        db_session,
        owner,
        due=due,
        integrations=[
            IntegrationLinkConfiguration(
                integration_id=integration.id, action_settings=ActionSettings()
            )
        ],
    )
    return task, integration


def _waiting_run(
    db_session: Session, task: ScheduledTask
) -> tuple[ScheduledTaskRun, ChatMessage]:
    """A run that ended after a connect card for an app."""
    run, response = _run_with_response(db_session, task, RunStatus.COMPLETE)
    db_session.flush()
    _connect_card(db_session, response)
    db_session.commit()
    sync_chat_run__no_commit(db_session, run)
    db_session.commit()
    return run, response


def _notification_links(
    db_session: Session, owner: User
) -> list[tuple[NotificationType, str]]:
    return [
        (notification.notif_type, (notification.additional_data or {})["link"])
        for notification in db_session.scalars(
            select(Notification).where(Notification.user_id == owner.id)
        )
    ]


def _approval_notification_dismissed(
    db_session: Session, owner: User, run: ScheduledTaskRun
) -> bool:
    """Whether the owner's approval notification of the run is dismissed."""
    [notification] = [
        notification
        for notification in db_session.scalars(
            select(Notification).where(
                Notification.user_id == owner.id,
                Notification.notif_type
                == NotificationType.SCHEDULED_TASK_AWAITING_APPROVAL,
            )
        )
        if (notification.additional_data or {})["run_id"] == str(run.id)
    ]
    db_session.refresh(notification)
    return notification.dismissed


def test_a_locked_read_sees_a_change_that_another_session_committed(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = create_scheduled_task(
        db_session=db_session,
        user_id=owner.id,
        name="Digest",
        prompt="Send the digest",
        rrule="DTSTART:20260101T090000\nRRULE:FREQ=DAILY",
        timezone="UTC",
        editor_mode="advanced",
    )
    db_session.commit()
    get_scheduled_task(db_session=db_session, task_id=task.id, user_id=owner.id)
    with get_session_with_current_tenant() as other_session:
        get_scheduled_task(
            db_session=other_session, task_id=task.id, user_id=owner.id
        ).status = ScheduledTaskStatus.PAUSED
        other_session.commit()

    locked = get_scheduled_task(
        db_session=db_session, task_id=task.id, user_id=owner.id, lock=True
    )

    assert locked.status == ScheduledTaskStatus.PAUSED
    db_session.commit()


@pytest.mark.parametrize(
    ("response_status", "run_status", "version", "notification", "error_class"),
    [
        (RunStatus.RUNNING, ScheduledTaskRunStatus.RUNNING, 0, None, None),
        (
            RunStatus.SUSPENDED,
            ScheduledTaskRunStatus.AWAITING_APPROVAL,
            1,
            NotificationType.SCHEDULED_TASK_AWAITING_APPROVAL,
            None,
        ),
        (RunStatus.COMPLETE, ScheduledTaskRunStatus.SUCCEEDED, 1, None, None),
        (
            RunStatus.LIMIT,
            ScheduledTaskRunStatus.SUCCEEDED,
            1,
            None,
            ScheduledTaskErrorClass.STEP_LIMIT,
        ),
        (
            RunStatus.CANCELLED,
            ScheduledTaskRunStatus.CANCELLED,
            1,
            None,
            ScheduledTaskErrorClass.USER_CANCELLED,
        ),
        (
            RunStatus.ERROR,
            ScheduledTaskRunStatus.FAILED,
            1,
            NotificationType.SCHEDULED_TASK_FAILED,
            ScheduledTaskErrorClass.AGENT_EXCEPTION,
        ),
    ],
)
def test_a_run_takes_the_status_of_its_chat_response(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
    response_status: RunStatus,
    run_status: ScheduledTaskRunStatus,
    version: int,
    notification: NotificationType | None,
    error_class: ScheduledTaskErrorClass | None,
) -> None:
    run, _ = _run_with_response(
        db_session,
        _task(db_session, owner),
        response_status,
        message="Three meetings and one launch.",
        failure=RunFailure(kind=RunFailureKind.EXECUTION, message="model down"),
    )

    sync_chat_run__no_commit(db_session, run)
    sync_chat_run__no_commit(db_session, run)
    db_session.commit()

    db_session.refresh(run)
    assert run.status == run_status
    assert run.error_class == error_class
    assert run.version == version
    assert _notification_links(db_session, owner) == (
        [
            (
                notification,
                f"/app?chatId={run.chat_session_id}&scheduledTask={run.task_id}",
            )
        ]
        if notification
        else []
    )
    if run_status == ScheduledTaskRunStatus.SUCCEEDED:
        assert run.summary == "Three meetings and one launch."
    if run_status == ScheduledTaskRunStatus.FAILED:
        assert run.error_detail == "model down"


def _system_stop_reason(response: ChatMessage) -> str | None:
    if response.response_status is None:
        raise RuntimeError("The response has no status")
    return overall_stop(response.response_status, response.response_failure).stop_reason


def _dispatch_with_fake_broker() -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []

    class _FakeApp:
        def send_task(self, name: str, **kwargs: Any) -> None:
            sent.append({"name": name, **kwargs})

    task_instance = dispatch_due_scheduled_tasks.run.__self__
    with patch.object(
        type(task_instance), "app", new_callable=PropertyMock, return_value=_FakeApp()
    ):
        dispatch_due_scheduled_tasks.run(
            tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE  # ty: ignore[invalid-argument-type]
        )
    return sent


def _dispatch_count_with_fake_broker() -> int:
    class _FakeApp:
        def send_task(self, name: str, **kwargs: Any) -> None:
            pass

    task_instance = dispatch_due_scheduled_tasks.run.__self__
    with patch.object(
        type(task_instance), "app", new_callable=PropertyMock, return_value=_FakeApp()
    ):
        return dispatch_due_scheduled_tasks.run(
            tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE  # ty: ignore[invalid-argument-type]
        )


def test_the_next_fire_cancels_a_run_that_waits_for_approval(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner, due=True)
    parked, response = _run_with_response(db_session, task, RunStatus.SUSPENDED)
    sync_chat_run__no_commit(db_session, parked)
    db_session.commit()

    sent = _dispatch_with_fake_broker()

    db_session.expire_all()
    runs = {
        run.id: run
        for run in db_session.scalars(
            select(ScheduledTaskRun).where(ScheduledTaskRun.task_id == task.id)
        )
    }
    assert runs[parked.id].status == ScheduledTaskRunStatus.CANCELLED
    assert runs[parked.id].error_class == "superseded_by_next_fire"
    [new_run] = [run for run_id, run in runs.items() if run_id != parked.id]
    assert new_run.status == ScheduledTaskRunStatus.QUEUED
    assert [UUID(message["kwargs"]["run_id"]) for message in sent] == [new_run.id]
    db_session.refresh(response)
    assert response.response_status == RunStatus.CANCELLED
    assert _system_stop_reason(response) == APPROVAL_EXPIRED
    assert _approval_notification_dismissed(db_session, owner, parked)
    assert response.response_failure is not None
    assert (
        response.response_failure.message == "The next scheduled run replaced this one."
    )


def test_a_fire_that_fails_to_dispatch_records_a_failed_run(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner, due=True)
    # A stored rule that does not parse, so advancing next_run_at raises.
    task.rrule = "not a rule"
    db_session.commit()

    sent = _dispatch_with_fake_broker()

    db_session.expire_all()
    assert sent == []
    [run] = _task_runs(db_session, task)
    assert run.status == ScheduledTaskRunStatus.FAILED
    # Paused, so the next tick does not fail on it again.
    assert task.status == ScheduledTaskStatus.PAUSED
    assert task.next_run_at is None


def test_the_last_fire_of_a_rule_completes_the_task(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    now = datetime.now(timezone.utc)
    fire = now - timedelta(minutes=10)
    task = create_scheduled_task(
        db_session=db_session,
        user_id=owner.id,
        name="Reminder",
        prompt="Remind me to send the report",
        rrule=f"DTSTART:{fire:%Y%m%dT%H%M00}\nRRULE:FREQ=DAILY;COUNT=1",
        timezone="UTC",
        editor_mode="advanced",
        # Saved before its only fire, which is due now.
        now=fire - timedelta(minutes=1),
    )
    db_session.commit()
    assert task.next_run_at is not None and task.next_run_at <= now

    sent = _dispatch_with_fake_broker()

    db_session.expire_all()
    [run] = _task_runs(db_session, task)
    assert run.status == ScheduledTaskRunStatus.QUEUED
    assert [UUID(message["kwargs"]["run_id"]) for message in sent] == [run.id]
    assert task.status == ScheduledTaskStatus.COMPLETED
    assert task.next_run_at is None
    assert _dispatch_with_fake_broker() == []


def test_a_run_that_waits_a_day_for_approval_is_cancelled(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner)
    now = datetime.now(timezone.utc)
    fresh, _ = _run_with_response(db_session, task, RunStatus.SUSPENDED)
    stale, response = _run_with_response(db_session, task, RunStatus.SUSPENDED)
    resumed, resumed_response = _run_with_response(
        db_session, task, RunStatus.SUSPENDED
    )
    _approval_request(db_session, response, now - timedelta(hours=25))
    _approval_request(db_session, resumed_response, now - timedelta(hours=1))
    for run in (fresh, stale, resumed):
        sync_chat_run__no_commit(db_session, run)
    stale.started_at = resumed.started_at = now - timedelta(hours=25)
    db_session.commit()

    cleanup_stuck_scheduled_runs.run(
        tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE  # ty: ignore[invalid-argument-type]
    )

    db_session.expire_all()
    assert fresh.status == ScheduledTaskRunStatus.AWAITING_APPROVAL
    assert resumed.status == ScheduledTaskRunStatus.AWAITING_APPROVAL
    assert stale.status == ScheduledTaskRunStatus.CANCELLED
    assert stale.error_class == "approval_timeout"
    assert response.response_status == RunStatus.CANCELLED
    assert response.response_failure is not None
    assert response.response_failure.kind == RunFailureKind.APPROVAL_EXPIRED
    assert _system_stop_reason(response) == APPROVAL_EXPIRED
    assert sorted(_open_notifications(db_session, owner)) == sorted(
        [str(fresh.id), str(resumed.id)]
    )


@pytest.mark.parametrize(
    "resumed_status",
    # An approval or a rejection resumes the response; it runs, then ends.
    [RunStatus.RUNNING, RunStatus.COMPLETE],
)
def test_a_decided_approval_dismisses_its_notification(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
    resumed_status: RunStatus,
) -> None:
    run, response = _run_with_response(
        db_session, _task(db_session, owner), RunStatus.SUSPENDED
    )
    sync_chat_run__no_commit(db_session, run)
    db_session.commit()
    assert not _approval_notification_dismissed(db_session, owner, run)

    response.response_status = resumed_status
    db_session.commit()
    sync_chat_run__no_commit(db_session, run)
    db_session.commit()

    assert _approval_notification_dismissed(db_session, owner, run)


def test_an_approval_dismisses_its_notification(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    run, response = _run_with_response(
        db_session, _task(db_session, owner), RunStatus.SUSPENDED
    )
    sync_chat_run__no_commit(db_session, run)
    db_session.commit()
    assert _open_notifications(db_session, owner) == [str(run.id)]

    response.response_status = RunStatus.RUNNING
    sync_chat_run__no_commit(db_session, run)
    db_session.commit()

    assert run.status == ScheduledTaskRunStatus.RUNNING
    assert _open_notifications(db_session, owner) == []


def test_a_run_chat_keeps_the_task_integrations_after_the_run_ends(
    db_session: Session,
    owner: User,
    cleanup: list[int],
) -> None:
    linked, linked_server = make_mcp_integration(
        db_session,
        server_url=f"https://linked-{uuid4().hex[:8]}.example.com/mcp",
        name=f"linked-{uuid4().hex[:8]}",
        tools=("send_report",),
    )
    other, _ = make_mcp_integration(
        db_session,
        server_url=f"https://other-{uuid4().hex[:8]}.example.com/mcp",
        name=f"other-{uuid4().hex[:8]}",
        tools=("search",),
    )
    cleanup += [linked.id, other.id]
    give_access(
        db_session,
        [linked, other],
        installation_policy=PluginInstallationPolicy.REQUIRED,
    )
    task_settings = ActionSettings(
        actions={
            stored_action_id(db_session, linked.id, "send_report"): LinkValue.ALLOW
        }
    )
    task = _task(
        db_session,
        owner,
        integrations=[
            IntegrationLinkConfiguration(
                integration_id=linked.id, action_settings=task_settings
            )
        ],
    )
    run, response = _run_with_response(db_session, task, RunStatus.RUNNING)
    chat_session_id = run.chat_session_id
    assert chat_session_id is not None

    def used() -> dict[int, ActionSettings]:
        return {
            integration_id: held.settings
            for integration_id, held in chat_integrations(
                db_session, owner.id, DEFAULT_PERSONA_ID, {}, run.chat_session_id
            ).items()
            if integration_id in (linked.id, other.id)
        }

    def proxy_used() -> dict[int, ActionSettings]:
        held = chat_session_integrations(db_session, owner.id, chat_session_id)
        assert held is not None
        return {
            integration_id: agent_integration.settings
            for integration_id, agent_integration in held.items()
            if integration_id in (linked.id, other.id)
        }

    assert used() == proxy_used() == {linked.id: task_settings}

    # A command of the run can outlive it; it never gains the agent's
    # integrations.
    response.response_status = RunStatus.COMPLETE
    db_session.commit()
    sync_chat_run__no_commit(db_session, run)
    db_session.commit()
    assert run.status == ScheduledTaskRunStatus.SUCCEEDED

    assert used() == proxy_used() == {linked.id: task_settings}

    # A deleted task takes its integrations away, without a fallback to the
    # agent's.
    soft_delete_scheduled_task(db_session=db_session, task_id=task.id, user_id=owner.id)
    db_session.commit()
    assert used() == proxy_used() == {}


def test_scheduled_chats_stay_out_of_the_chat_history(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner)
    run, _ = _run_with_response(db_session, task, RunStatus.COMPLETE)
    normal = create_chat_session(
        db_session, description="mine", user_id=owner.id, persona_id=DEFAULT_PERSONA_ID
    )

    listed = get_chat_sessions_by_user(
        user_id=owner.id, deleted=False, db_session=db_session
    )

    assert [chat.id for chat in listed] == [normal.id]
    assert run.chat_session_id not in {chat.id for chat in listed}
    assert task.status == ScheduledTaskStatus.ACTIVE


def test_a_task_ask_ignores_the_owners_always_allow(
    db_session: Session,
    owner: User,
    cleanup: list[int],
) -> None:
    linked, _ = make_mcp_integration(
        db_session,
        server_url=f"https://ask-{uuid4().hex[:8]}.example.com/mcp",
        name=f"ask-{uuid4().hex[:8]}",
        tools=("send_report",),
    )
    cleanup.append(linked.id)
    give_access(
        db_session, [linked], installation_policy=PluginInstallationPolicy.REQUIRED
    )
    send_report = stored_action_id(db_session, linked.id, "send_report")
    db_session.add(
        IntegrationActionPolicy(
            integration_id=linked.id,
            action_id=send_report,
            user_id=owner.id,
            policy=IntegrationActionPolicyValue.ALLOW,
        )
    )
    task = _task(
        db_session,
        owner,
        integrations=[
            IntegrationLinkConfiguration(
                integration_id=linked.id,
                action_settings=ActionSettings(default=LinkValue.ASK),
            )
        ],
    )
    run, _ = _run_with_response(db_session, task, RunStatus.RUNNING)
    chat_session_id = run.chat_session_id
    assert chat_session_id is not None

    def policy() -> EffectivePolicy:
        return resolve_chat_action_policies(
            db_session,
            integration=linked,
            action_ids=[send_report],
            user_id=owner.id,
            chat_session_id=chat_session_id,
        )[send_report]

    assert policy() is EffectivePolicy.ASK

    mark_run_status(
        db_session=db_session, run_id=run.id, status=ScheduledTaskRunStatus.SUCCEEDED
    )
    db_session.commit()

    assert policy() is EffectivePolicy.ASK


def test_a_run_lets_the_auto_approve_model_decide_a_task_ask(
    db_session: Session,
    owner: User,
    cleanup: list[int],
) -> None:
    """Nobody watches a run, so its chat is in the Auto approval mode: the
    Auto Approve Model decides an action that the task sets to Ask."""
    linked, _ = make_mcp_integration(
        db_session,
        server_url=f"https://auto-{uuid4().hex[:8]}.example.com/mcp",
        name=f"auto-{uuid4().hex[:8]}",
        tools=("send_report",),
    )
    cleanup.append(linked.id)
    give_access(
        db_session, [linked], installation_policy=PluginInstallationPolicy.REQUIRED
    )
    send_report = stored_action_id(db_session, linked.id, "send_report")
    task = _task(
        db_session,
        owner,
        integrations=[
            IntegrationLinkConfiguration(
                integration_id=linked.id,
                action_settings=ActionSettings(default=LinkValue.ASK),
            )
        ],
    )
    run = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.MANUAL_RUN_NOW,
    )
    db_session.commit()
    started = _start_run(run.id)
    assert started is not None
    _, chat_session_id, _, _ = started

    assert (
        resolve_chat_action_policies(
            db_session,
            integration=linked,
            action_ids=[send_report],
            user_id=owner.id,
            chat_session_id=chat_session_id,
        )[send_report]
        is EffectivePolicy.AUTO
    )


def test_a_run_over_budget_fails_before_its_chat(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner)
    run = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.MANUAL_RUN_NOW,
    )
    db_session.commit()

    def over_budget(_user: User) -> None:
        raise OnyxError(OnyxErrorCode.RATE_LIMITED, "Budget used up")

    with patch("onyx.scheduled_tasks.executor.check_token_rate_limits", over_budget):
        run_scheduled_task_logic(run.id)

    db_session.expire_all()
    assert run.status == ScheduledTaskRunStatus.FAILED
    assert run.chat_session_id is None
    assert run.error_detail == "Budget used up"
    assert run.error_class == ScheduledTaskErrorClass.RATE_LIMITED
    assert _notification_links(db_session, owner) == [
        (NotificationType.SCHEDULED_TASK_FAILED, f"/app/automations/{task.id}")
    ]


def test_a_fire_does_not_cancel_a_run_that_an_approval_resumed(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner)
    run, response = _run_with_response(db_session, task, RunStatus.SUSPENDED)
    sync_chat_run__no_commit(db_session, run)
    db_session.commit()
    # The approval resumed the response on an API server; the run status has
    # not followed yet.
    response.response_status = RunStatus.RUNNING
    db_session.commit()
    cache = get_cache_backend()
    cache.set(_owner_key(response.id), "{}", ex=60)
    try:
        cancel_parked_runs__no_commit(
            db_session,
            POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
            [run],
            ScheduledTaskErrorClass.SUPERSEDED_BY_NEXT_FIRE,
            _APPROVAL_WAIT_ENDED[ScheduledTaskErrorClass.SUPERSEDED_BY_NEXT_FIRE],
        )
        db_session.commit()
    finally:
        cache.delete(_owner_key(response.id))

    db_session.expire_all()
    assert response.response_status == RunStatus.RUNNING
    assert run.status == ScheduledTaskRunStatus.RUNNING


def test_deleting_a_running_run_chat_cancels_the_run(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner, due=True)
    run, _ = _run_with_response(db_session, task, RunStatus.RUNNING)
    assert run.chat_session_id is not None
    delete_chat_session(owner.id, run.chat_session_id, db_session, hard_delete=True)

    sent = _dispatch_with_fake_broker()

    db_session.expire_all()
    assert run.status == ScheduledTaskRunStatus.CANCELLED
    assert run.error_class == ScheduledTaskErrorClass.CHAT_DELETED
    assert run.chat_session_id is None
    assert len(sent) == 1


def test_a_run_sends_its_turn_in_the_task_time_zone(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner)
    task.timezone = "America/Los_Angeles"
    run = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.MANUAL_RUN_NOW,
    )
    db_session.commit()
    sent: list[SendMessageRequest] = []

    def capture_turn(new_msg_req: SendMessageRequest, **_kwargs: object) -> None:
        sent.append(new_msg_req)

    with patch("onyx.scheduled_tasks.executor.run_chat_turn", capture_turn):
        run_scheduled_task_logic(run.id)

    assert [request.timezone for request in sent] == ["America/Los_Angeles"]


def test_a_run_sends_the_picks_of_its_prompt(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner)
    task.prompt = "Use /pptx for the weekly deck."
    picks: list[Mention] = [SkillMention(name="pptx")]
    task.mentions = picks
    run = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.MANUAL_RUN_NOW,
    )
    db_session.commit()
    sent: list[SendMessageRequest] = []

    def capture_turn(new_msg_req: SendMessageRequest, **_kwargs: object) -> None:
        sent.append(new_msg_req)

    with patch("onyx.scheduled_tasks.executor.run_chat_turn", capture_turn):
        run_scheduled_task_logic(run.id)

    assert [request.mentions for request in sent] == [[SkillMention(name="pptx")]]


def test_a_run_whose_pick_the_owner_lacks_fails_with_the_skill_name(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
    default_llm_provider: None,  # noqa: ARG001
) -> None:
    task = _task(db_session, owner)
    task.prompt = "Use /no-such-skill for the weekly deck."
    picks: list[Mention] = [SkillMention(name="no-such-skill")]
    task.mentions = picks
    run = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.MANUAL_RUN_NOW,
    )
    db_session.commit()

    run_scheduled_task_logic(run.id)

    db_session.expire_all()
    assert run.status == ScheduledTaskRunStatus.FAILED
    assert run.error_detail == (
        "The skill /no-such-skill is not available to you. Remove it, or ask an "
        "admin for access."
    )
    assert _notifications(db_session, owner) == [NotificationType.SCHEDULED_TASK_FAILED]


def test_a_run_chat_accepts_picks_of_the_task_integrations(
    db_session: Session,
    owner: User,
    cleanup: list[int],
) -> None:
    """A run's integration picks follow the task's links, not Default Chat."""
    linked, _ = make_mcp_integration(
        db_session,
        server_url=f"https://linked-{uuid4().hex[:8]}.example.com/mcp",
        name=f"linked-{uuid4().hex[:8]}",
        tools=("send_report",),
    )
    other, _ = make_mcp_integration(
        db_session,
        server_url=f"https://other-{uuid4().hex[:8]}.example.com/mcp",
        name=f"other-{uuid4().hex[:8]}",
        tools=("search",),
    )
    cleanup += [linked.id, other.id]
    # On for Default Chat: only `other`. The task links only `linked`.
    give_access(
        db_session, [linked], installation_policy=PluginInstallationPolicy.AVAILABLE
    )
    give_access(
        db_session, [other], installation_policy=PluginInstallationPolicy.REQUIRED
    )
    task = _task(
        db_session,
        owner,
        integrations=[
            IntegrationLinkConfiguration(
                integration_id=linked.id,
                action_settings=ActionSettings(
                    actions={
                        stored_action_id(
                            db_session, linked.id, "send_report"
                        ): LinkValue.ALLOW
                    }
                ),
            )
        ],
    )
    run, _ = _run_with_response(db_session, task, RunStatus.RUNNING)
    picks: list[Mention] = [
        IntegrationMention(integration_id=linked.id),
        IntegrationMention(integration_id=other.id),
    ]

    accepted = mentionable_integrations(
        owner,
        DEFAULT_PERSONA_ID,
        [picks],
        db_session,
        chat_session_id=run.chat_session_id,
    )

    assert set(accepted) == {linked.id}


def test_a_run_of_a_deactivated_owner_fails_before_its_chat(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner)
    run = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.MANUAL_RUN_NOW,
    )
    owner.is_active = False
    db_session.commit()
    try:
        run_scheduled_task_logic(run.id)
    finally:
        owner.is_active = True
        db_session.commit()

    db_session.expire_all()
    assert run.status == ScheduledTaskRunStatus.FAILED
    assert run.chat_session_id is None
    assert run.error_class == ScheduledTaskErrorClass.OWNER_CANNOT_CHAT
    # Paused, so later fires do not fail and notify again.
    assert task.status == ScheduledTaskStatus.PAUSED
    assert task.next_run_at is None
    assert _notifications(db_session, owner) == [NotificationType.SCHEDULED_TASK_FAILED]


def test_a_last_run_whose_owner_cannot_chat_keeps_the_task_completed(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner)
    task.status = ScheduledTaskStatus.COMPLETED
    task.next_run_at = None
    run = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
    )
    owner.is_active = False
    db_session.commit()
    try:
        run_scheduled_task_logic(run.id)
    finally:
        owner.is_active = True
        db_session.commit()

    db_session.expire_all()
    assert run.error_class == ScheduledTaskErrorClass.OWNER_CANNOT_CHAT
    assert run.error_detail == "The automation owner can no longer chat."
    assert task.status == ScheduledTaskStatus.COMPLETED


def test_an_unexpected_error_keeps_no_detail_for_the_owner(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    run = insert_run(
        db_session=db_session,
        task_id=_task(db_session, owner).id,
        trigger_source=ScheduledTaskTriggerSource.MANUAL_RUN_NOW,
    )
    # A concurrent sync can leave an integration name on the running row.
    run.error_detail = "Google Drive"
    db_session.commit()

    _fail(run.id, ValueError("postgres://internal-host"))

    db_session.expire_all()
    assert run.status == ScheduledTaskRunStatus.FAILED
    assert run.error_class == ScheduledTaskErrorClass.AGENT_EXCEPTION
    assert run.error_detail is None


def test_a_fire_skips_while_a_parked_run_cannot_be_cancelled(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner, due=True)
    parked, response = _run_with_response(db_session, task, RunStatus.SUSPENDED)
    sync_chat_run__no_commit(db_session, parked)
    db_session.commit()
    cache = get_cache_backend()
    cache.set(_owner_key(response.id), "{}", ex=60)
    try:
        sent = _dispatch_with_fake_broker()
    finally:
        cache.delete(_owner_key(response.id))

    db_session.expire_all()
    statuses = sorted(
        run.status
        for run in db_session.scalars(
            select(ScheduledTaskRun).where(ScheduledTaskRun.task_id == task.id)
        )
    )
    assert parked.status == ScheduledTaskRunStatus.AWAITING_APPROVAL
    assert statuses == sorted(
        [ScheduledTaskRunStatus.AWAITING_APPROVAL, ScheduledTaskRunStatus.SKIPPED]
    )
    assert sent == []


def test_a_turn_stopped_at_the_chat_deadline_fails_its_run(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    run, _ = _run_with_response(
        db_session,
        _task(db_session, owner),
        RunStatus.CANCELLED,
        failure=RunFailure(
            kind=RunFailureKind.DEADLINE,
            message="The run was stopped at its deadline.",
        ),
    )

    sync_chat_run__no_commit(db_session, run)
    db_session.commit()

    db_session.refresh(run)
    assert run.status == ScheduledTaskRunStatus.FAILED
    assert run.error_class == "timeout"
    assert _notifications(db_session, owner) == [NotificationType.SCHEDULED_TASK_FAILED]


def _task_runs(db_session: Session, task: ScheduledTask) -> list[ScheduledTaskRun]:
    db_session.expire_all()
    return list(
        db_session.scalars(
            select(ScheduledTaskRun).where(ScheduledTaskRun.task_id == task.id)
        )
    )


def test_a_queued_run_fails_only_after_the_scheduled_residency(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner)
    now = datetime.now(timezone.utc)
    waiting = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
    )
    waiting.started_at = now - timedelta(minutes=30)
    stuck = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
    )
    stuck.started_at = now - timedelta(
        seconds=SCHEDULED_RUN_QUEUE_RESIDENCY_SECONDS + 60
    )
    db_session.commit()

    cleanup_stuck_scheduled_runs.run(
        tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE  # ty: ignore[invalid-argument-type]
    )

    db_session.expire_all()
    assert waiting.status == ScheduledTaskRunStatus.QUEUED
    assert stuck.status == ScheduledTaskRunStatus.FAILED
    assert stuck.error_class == ScheduledTaskErrorClass.NO_WORKER
    # A dropped run is shown only in the run history.
    assert _notifications(db_session, owner) == []


def test_a_fire_skips_while_a_prior_run_is_queued(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner, due=True)
    queued = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
    )
    started_at = datetime.now(timezone.utc) - timedelta(minutes=20)
    queued.started_at = started_at
    db_session.commit()

    sent = _dispatch_with_fake_broker()

    runs = {run.id: run for run in _task_runs(db_session, task)}
    # The queued run keeps its queue age and is not sent again.
    assert runs.pop(queued.id).started_at == started_at
    [skipped] = runs.values()
    assert skipped.status == ScheduledTaskRunStatus.SKIPPED
    assert skipped.skip_reason == ScheduledTaskSkipReason.PRIOR_IN_FLIGHT
    assert task.next_run_at is not None
    assert task.next_run_at > datetime.now(timezone.utc)
    assert sent == []


def test_a_fire_sends_its_run_to_the_executor(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner, due=True)
    fire_at = task.next_run_at
    assert fire_at is not None

    sent = _dispatch_with_fake_broker()

    [run] = _task_runs(db_session, task)
    assert run.status == ScheduledTaskRunStatus.QUEUED
    assert sent == [
        {
            "name": OnyxCeleryTask.SCHEDULED_TASKS_RUN,
            "kwargs": {
                "run_id": str(run.id),
                "tenant_id": POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
            },
            "headers": {FIRE_AT_HEADER: fire_at.isoformat()},
            "queue": OnyxCeleryQueues.SCHEDULED_TASKS,
            "priority": OnyxCeleryPriority.MEDIUM,
            "expires": SCHEDULED_RUN_QUEUE_RESIDENCY_SECONDS,
        }
    ]


def test_a_fire_skips_while_a_prior_run_is_running(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner, due=True)
    running, response = _run_with_response(db_session, task, RunStatus.RUNNING)
    cache = get_cache_backend()
    cache.set(_owner_key(response.id), "{}", ex=60)
    try:
        sent = _dispatch_with_fake_broker()
    finally:
        cache.delete(_owner_key(response.id))

    runs = {run.id: run for run in _task_runs(db_session, task)}
    assert runs.pop(running.id).status == ScheduledTaskRunStatus.RUNNING
    [skipped] = runs.values()
    assert skipped.status == ScheduledTaskRunStatus.SKIPPED
    assert skipped.skip_reason == ScheduledTaskSkipReason.PRIOR_IN_FLIGHT
    assert sent == []


def test_a_queued_run_of_a_deleted_task_is_cancelled_before_its_chat(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner)
    run = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.MANUAL_RUN_NOW,
    )
    task.deleted = True
    db_session.commit()

    run_scheduled_task_logic(run.id)

    db_session.expire_all()
    assert run.status == ScheduledTaskRunStatus.CANCELLED
    assert run.chat_session_id is None


def test_a_run_counts_its_time_from_its_start_not_its_queue_time(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner)
    run = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
    )
    run.started_at = datetime.now(timezone.utc) - timedelta(hours=2)
    db_session.commit()

    before_start = datetime.now(timezone.utc)
    assert _start_run(run.id) is not None
    db_session.expire_all()
    _sync_chat_runs(
        db_session, POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE, datetime.now(timezone.utc)
    )
    db_session.commit()

    db_session.expire_all()
    assert run.status == ScheduledTaskRunStatus.RUNNING
    assert run.started_at >= before_start


def test_a_started_run_without_a_response_fails_after_the_start_limit(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner)
    now = datetime.now(timezone.utc)
    runs: list[ScheduledTaskRun] = []
    for age in (timedelta(minutes=1), NO_RESPONSE_OLDER_THAN + timedelta(minutes=1)):
        chat = create_chat_session(
            db_session,
            description=task.name,
            user_id=task.user_id,
            persona_id=DEFAULT_PERSONA_ID,
        )
        run = insert_run(
            db_session=db_session,
            task_id=task.id,
            trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
        )
        mark_run_status(
            db_session=db_session,
            run_id=run.id,
            status=ScheduledTaskRunStatus.RUNNING,
            chat_session_id=chat.id,
            started_at=now - age,
        )
        runs.append(run)
    db_session.commit()

    _sync_chat_runs(db_session, POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE, now)
    db_session.commit()

    db_session.expire_all()
    fresh, stuck = runs
    assert fresh.status == ScheduledTaskRunStatus.RUNNING
    assert stuck.status == ScheduledTaskRunStatus.FAILED
    assert stuck.error_class == ScheduledTaskErrorClass.WORKER_STOPPED
    assert _notifications(db_session, owner) == []


def test_a_failure_committed_after_the_snapshot_is_not_dropped(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner)
    now = datetime.now(timezone.utc)
    chat = create_chat_session(
        db_session,
        description=task.name,
        user_id=task.user_id,
        persona_id=DEFAULT_PERSONA_ID,
    )
    run = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
    )
    mark_run_status(
        db_session=db_session,
        run_id=run.id,
        status=ScheduledTaskRunStatus.RUNNING,
        chat_session_id=chat.id,
        started_at=now - NO_RESPONSE_OLDER_THAN - timedelta(minutes=1),
    )
    db_session.commit()
    snapshot = list_chat_runs_in_flight(db_session=db_session)

    # The worker records its own failure after the dispatcher's read.
    with get_session_with_current_tenant() as worker_session:
        mark_run_status(
            db_session=worker_session,
            run_id=run.id,
            status=ScheduledTaskRunStatus.FAILED,
            error_class=ScheduledTaskErrorClass.AGENT_EXCEPTION,
            error_detail="The model failed",
        )
        worker_session.commit()

    with patch(
        "onyx.background.celery.tasks.scheduled_tasks.tasks.list_chat_runs_in_flight",
        return_value=snapshot,
    ):
        _sync_chat_runs(db_session, POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE, now)
    db_session.commit()

    db_session.expire_all()
    assert run.status == ScheduledTaskRunStatus.FAILED
    assert run.error_class == ScheduledTaskErrorClass.AGENT_EXCEPTION


def test_a_fire_that_hits_a_passing_error_keeps_its_schedule(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner, due=True)
    due_at = task.next_run_at

    with patch(
        "onyx.background.celery.tasks.scheduled_tasks.tasks.cancel_parked_runs__no_commit",
        side_effect=RuntimeError("cache down"),
    ):
        sent = _dispatch_with_fake_broker()

    db_session.expire_all()
    assert sent == []
    [run] = _task_runs(db_session, task)
    assert run.status == ScheduledTaskRunStatus.FAILED
    assert run.error_detail == "The scheduled run could not be started"
    assert _notifications(db_session, owner) == [NotificationType.SCHEDULED_TASK_FAILED]
    # Only this fire is skipped; the task keeps running on schedule.
    assert task.status == ScheduledTaskStatus.ACTIVE
    assert task.next_run_at is not None and due_at is not None
    assert task.next_run_at > due_at


def test_a_second_approval_wait_shows_its_notification_again(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    run, response = _run_with_response(
        db_session, _task(db_session, owner), RunStatus.SUSPENDED
    )
    sync_chat_run__no_commit(db_session, run)
    response.response_status = RunStatus.RUNNING
    sync_chat_run__no_commit(db_session, run)
    db_session.commit()
    assert _open_notifications(db_session, owner) == []

    response.response_status = RunStatus.SUSPENDED
    sync_chat_run__no_commit(db_session, run)
    db_session.commit()

    assert run.status == ScheduledTaskRunStatus.AWAITING_APPROVAL
    assert _open_notifications(db_session, owner) == [str(run.id)]


def test_a_run_the_broker_rejects_fails_and_tells_the_owner(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner)
    run = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.MANUAL_RUN_NOW,
    )
    db_session.commit()

    class _DownBroker:
        def send_task(self, name: str, **kwargs: Any) -> None:  # noqa: ARG002
            raise ConnectionError("broker down")

    assert not send_scheduled_run(
        _DownBroker(),  # ty: ignore[invalid-argument-type]
        run.id,
        POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
    )

    db_session.expire_all()
    [failed] = _task_runs(db_session, task)
    assert failed.status == ScheduledTaskRunStatus.FAILED
    assert not has_in_flight_run_for_task(db_session=db_session, task_id=task.id)
    assert _notifications(db_session, owner) == [NotificationType.SCHEDULED_TASK_FAILED]


def test_the_dispatcher_counts_only_fires_it_handled(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    _task(db_session, owner, due=True)

    with patch(
        "onyx.background.celery.tasks.scheduled_tasks.tasks.advance_next_run_at",
        side_effect=RuntimeError("cannot advance"),
    ):
        assert _dispatch_count_with_fake_broker() == 0


def test_the_latest_run_breaks_start_time_ties_like_the_run_history(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner)
    runs = [
        insert_run(
            db_session=db_session,
            task_id=task.id,
            trigger_source=ScheduledTaskTriggerSource.MANUAL_RUN_NOW,
            status=ScheduledTaskRunStatus.SKIPPED,
        )
        for _ in range(5)
    ]
    for run in runs:
        run.started_at = runs[0].started_at
    db_session.commit()

    latest = latest_runs_for_tasks(db_session, [task.id])[task.id]
    assert latest.id == max(run.id for run in runs)


def test_a_run_that_needs_an_integration_fails_and_the_next_fire_runs(
    db_session: Session,
    owner: User,
    cleanup: list[int],
) -> None:
    task, _ = _broken_task(db_session, owner, cleanup, due=True)
    failed, response = _waiting_run(db_session, task)

    sent = _dispatch_with_fake_broker()

    db_session.expire_all()
    assert failed.status == ScheduledTaskRunStatus.FAILED
    assert failed.error_class == ScheduledTaskErrorClass.NEEDS_INTEGRATION
    assert failed.error_detail == "Linear"
    # The connect card stays in the run chat.
    assert response.response_status == RunStatus.COMPLETE
    [new_run] = [run for run in _task_runs(db_session, task) if run.id != failed.id]
    assert new_run.status == ScheduledTaskRunStatus.QUEUED
    assert [UUID(message["kwargs"]["run_id"]) for message in sent] == [new_run.id]
    assert _notifications(db_session, owner) == [
        NotificationType.SCHEDULED_TASK_NEEDS_SIGN_IN
    ]


def test_a_fire_and_a_sync_that_fails_its_parked_run_do_not_deadlock(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = _task(db_session, owner, due=True)
    for _ in range(4):
        insert_run(
            db_session=db_session,
            task_id=task.id,
            trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
            status=ScheduledTaskRunStatus.FAILED,
        ).started_at = datetime.now(timezone.utc) - timedelta(days=1)
    run, _ = _run_with_response(db_session, task, RunStatus.SUSPENDED)
    sync_chat_run__no_commit(db_session, run)
    db_session.commit()
    assert run.status == ScheduledTaskRunStatus.AWAITING_APPROVAL
    monkeypatch.setattr(
        "onyx.background.celery.tasks.scheduled_tasks.tasks._sync_chat_runs",
        lambda *_args, **_kwargs: None,
    )
    # A sync holds the parked run. The fire takes the task, then waits for
    # the run.
    get_run(db_session=db_session, run_id=run.id, for_update=True)
    thread = threading.Thread(target=_dispatch_with_fake_broker)
    thread.start()
    blocked = False
    deadline = time.monotonic() + 10
    try:
        while thread.is_alive() and not blocked and time.monotonic() < deadline:
            blocked = bool(
                db_session.execute(
                    text(
                        "SELECT count(*) FROM pg_locks WHERE NOT granted "
                        "AND pg_backend_pid() = ANY(pg_blocking_pids(pid))"
                    )
                ).scalar_one()
            )
            thread.join(timeout=0.1)
        # The fifth failure does not wait for the task that the fire holds.
        mark_run_status(
            db_session=db_session,
            run_id=run.id,
            status=ScheduledTaskRunStatus.FAILED,
            error_class=ScheduledTaskErrorClass.AGENT_EXCEPTION,
        )
    finally:
        db_session.commit()
        thread.join(timeout=10)

    assert blocked
    assert not thread.is_alive()
    db_session.expire_all()
    # The fire cancels the run that it replaces and queues its own; the
    # task stays active, and the next failure pauses it.
    assert task.status == ScheduledTaskStatus.ACTIVE
    statuses = [r.status for r in _task_runs(db_session, task)]
    assert sorted(statuses) == sorted(
        [ScheduledTaskRunStatus.FAILED] * 4
        + [ScheduledTaskRunStatus.CANCELLED, ScheduledTaskRunStatus.QUEUED]
    )


def test_a_task_deleted_during_the_streak_check_sends_no_pause_notice(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner)
    for _ in range(4):
        insert_run(
            db_session=db_session,
            task_id=task.id,
            trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
            status=ScheduledTaskRunStatus.FAILED,
        ).started_at = datetime.now(timezone.utc) - timedelta(days=1)
    last = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
    )
    db_session.commit()
    assert last.task.deleted is False
    # The owner deletes the task after this session read it.
    with get_session_with_current_tenant() as other:
        soft_delete_scheduled_task(db_session=other, task_id=task.id, user_id=owner.id)
        other.commit()

    mark_run_status(
        db_session=db_session,
        run_id=last.id,
        status=ScheduledTaskRunStatus.FAILED,
        error_class=ScheduledTaskErrorClass.TIMEOUT,
    )
    db_session.commit()

    assert NotificationType.SCHEDULED_TASK_PAUSED not in _notifications(
        db_session, owner
    )


@pytest.mark.parametrize("minutes_since_answer", [0, 10])
def test_a_sync_keeps_a_run_running_while_an_answer_resumes_its_response(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
    minutes_since_answer: int,
) -> None:
    task = _task(db_session, owner)
    run, response = _run_with_response(db_session, task, RunStatus.SUSPENDED)
    # The owner decided the approval; the continuation has not started yet.
    for approval in db_session.scalars(
        select(ApprovalRequest).where(
            ApprovalRequest.chat_session_id == run.chat_session_id
        )
    ):
        approval.decision = ApprovalDecision.APPROVED
        approval.decided_at = datetime.now(timezone.utc) - timedelta(
            minutes=minutes_since_answer
        )
    db_session.commit()

    sync_chat_run__no_commit(db_session, run)
    db_session.commit()

    db_session.expire_all()
    if minutes_since_answer:
        # The continuation never started (for example over the usage limit):
        # the run parks, so the next fire and the approval expiry end it.
        assert run.status == ScheduledTaskRunStatus.AWAITING_APPROVAL
    else:
        assert run.status == ScheduledTaskRunStatus.RUNNING
        assert _notifications(db_session, owner) == []


@pytest.mark.parametrize("success_in_streak", [False, True])
def test_a_task_pauses_when_its_last_5_runs_failed(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
    success_in_streak: bool,
) -> None:
    task = _task(db_session, owner, due=True)
    now = datetime.now(timezone.utc)
    first = "SUCCEEDED" if success_in_streak else "FAILED"
    # A skipped fire is not a run, so it does not break the streak.
    statuses = [first, "FAILED", "FAILED", "SKIPPED", "FAILED", "QUEUED"]
    runs = [
        insert_run(
            db_session=db_session,
            task_id=task.id,
            trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
            status=ScheduledTaskRunStatus(status),
        )
        for status in statuses
    ]
    for hours_ago, run in zip(range(len(runs), 0, -1), runs, strict=True):
        run.started_at = now - timedelta(hours=hours_ago)
    last = runs[-1]
    db_session.commit()

    mark_run_status(
        db_session=db_session,
        run_id=last.id,
        status=ScheduledTaskRunStatus.FAILED,
        error_class=ScheduledTaskErrorClass.TIMEOUT,
    )
    db_session.commit()

    db_session.expire_all()
    paused = NotificationType.SCHEDULED_TASK_PAUSED in _notifications(db_session, owner)
    if success_in_streak:
        assert task.status == ScheduledTaskStatus.ACTIVE
        assert not paused
    else:
        assert task.status == ScheduledTaskStatus.PAUSED
        assert task.next_run_at is None
        assert paused


@pytest.mark.parametrize(
    "dropped",
    [ScheduledTaskErrorClass.NO_WORKER, ScheduledTaskErrorClass.WORKER_STOPPED],
)
def test_dropped_runs_do_not_pause_a_task(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
    dropped: ScheduledTaskErrorClass,
) -> None:
    task = _task(db_session, owner, due=True)
    now = datetime.now(timezone.utc)
    # Four real failures, then a dropped run: the dropped run does not count.
    runs = [
        insert_run(
            db_session=db_session,
            task_id=task.id,
            trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
            status=ScheduledTaskRunStatus.QUEUED,
        )
        for _ in range(FAILED_RUNS_BEFORE_PAUSE)
    ]
    for hours_ago, run in zip(range(len(runs), 0, -1), runs, strict=True):
        run.started_at = now - timedelta(hours=hours_ago)
    db_session.commit()

    for run in runs[:-1]:
        mark_run_status(
            db_session=db_session,
            run_id=run.id,
            status=ScheduledTaskRunStatus.FAILED,
            error_class=ScheduledTaskErrorClass.TIMEOUT,
        )
    mark_run_status(
        db_session=db_session,
        run_id=runs[-1].id,
        status=ScheduledTaskRunStatus.FAILED,
        error_class=dropped,
    )
    db_session.commit()

    db_session.expire_all()
    assert task.status == ScheduledTaskStatus.ACTIVE
    assert _notifications(db_session, owner) == []


def test_only_a_connect_card_fails_a_finished_run(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
    nothing_signed_in: None,  # noqa: ARG001
) -> None:
    task = _task(db_session, owner)
    plain, _ = _run_with_response(db_session, task, RunStatus.COMPLETE, message="ok")
    carded, carded_response = _run_with_response(db_session, task, RunStatus.COMPLETE)
    db_session.flush()
    _connect_card(db_session, carded_response)
    db_session.commit()
    for run in (plain, carded):
        sync_chat_run__no_commit(db_session, run)
    db_session.commit()

    db_session.expire_all()
    assert plain.status == ScheduledTaskRunStatus.SUCCEEDED
    assert carded.status == ScheduledTaskRunStatus.FAILED
    assert carded.error_class == ScheduledTaskErrorClass.NEEDS_INTEGRATION
    assert carded.error_detail == "Linear"


def test_only_an_unanswered_needed_card_fails_a_finished_run(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
    nothing_signed_in: None,  # noqa: ARG001
) -> None:
    """A proactive card and a card answered Connect do not fail the run; a
    card that a subagent of the run showed does."""
    task = _task(db_session, owner)
    proactive, proactive_response = _run_with_response(
        db_session, task, RunStatus.COMPLETE, message="ok"
    )
    _connect_card(db_session, proactive_response, proactive=True)
    answered, answered_response = _run_with_response(
        db_session, task, RunStatus.COMPLETE, message="ok"
    )
    db_session.flush()
    connected = _connect_card(
        db_session,
        answered_response,
        outcome=QuestionOutcome.ANSWERED,
        answer=CONNECTED_LABEL,
    )
    # Answered before the response ended, so no follow-up turn is due.
    db_session.get_one(QuestionRequest, connected).resolved_at = datetime(
        2000, 1, 1, tzinfo=timezone.utc
    )
    delegated, delegated_response = _run_with_response(
        db_session, task, RunStatus.COMPLETE, message="ok"
    )
    db_session.flush()
    # The subagent's card belongs to the run's chat, on the subagent's
    # response.
    offer_apps__no_commit(
        db_session,
        chat_session_id=delegated_response.chat_session_id,
        response_id=_subagent_response(db_session, delegated_response).id,
        tool_call_id="offer",
        targets=[ConnectTarget(integration_id=1, name="Linear")],
    )
    db_session.commit()
    for run in (proactive, answered, delegated):
        sync_chat_run__no_commit(db_session, run)
    db_session.commit()

    db_session.expire_all()
    assert proactive.status == ScheduledTaskRunStatus.SUCCEEDED
    assert answered.status == ScheduledTaskRunStatus.SUCCEEDED
    assert delegated.status == ScheduledTaskRunStatus.FAILED
    assert delegated.error_class == ScheduledTaskErrorClass.NEEDS_INTEGRATION
    assert delegated.error_detail == "Linear"


def test_a_follow_up_turn_fails_while_an_earlier_needed_card_is_unanswered(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
    nothing_signed_in: None,  # noqa: ARG001
) -> None:
    """The run's turn needs two apps and the owner connects one: the hidden
    follow-up turn that the connection starts finishes, and the run fails on
    the other app's card, which the first turn showed."""
    task = _task(db_session, owner)
    run, response = _run_with_response(db_session, task, RunStatus.COMPLETE)
    db_session.flush()
    _connect_card(
        db_session,
        response,
        "Linear",
        outcome=QuestionOutcome.ANSWERED,
        answer=CONNECTED_LABEL,
    )
    _connect_card(db_session, response, "GitHub", integration_id=2)
    connected = ChatMessage(
        chat_session_id=response.chat_session_id,
        parent_message_id=response.id,
        message="Linear is connected.",
        token_count=3,
        message_type=MessageType.AGENT_RESULTS,
    )
    db_session.add(connected)
    db_session.flush()
    db_session.add(
        ChatMessage(
            chat_session_id=response.chat_session_id,
            parent_message_id=connected.id,
            message="Digest sent.",
            token_count=3,
            message_type=MessageType.ASSISTANT,
            response_status=RunStatus.COMPLETE,
        )
    )
    db_session.commit()

    sync_chat_run__no_commit(db_session, run)
    db_session.commit()

    db_session.expire_all()
    assert run.status == ScheduledTaskRunStatus.FAILED
    assert run.error_class == ScheduledTaskErrorClass.NEEDS_INTEGRATION
    assert run.error_detail == "GitHub"


def test_a_new_offer_replaces_the_open_card_of_its_app(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
    nothing_signed_in: None,  # noqa: ARG001
) -> None:
    """A later offer of the app closes the run's open card of it and opens
    the newest one, which stays needed although the later offer was
    unprompted; the run fails on that card alone."""
    task = _task(db_session, owner)
    run, response = _run_with_response(db_session, task, RunStatus.COMPLETE)
    db_session.flush()
    _connect_card(db_session, response, "Linear")
    db_session.commit()
    _open_offer(
        ConnectorTurn(owner, response.chat_session_id),
        ToolInvocation(
            call_id="again",
            arguments={},
            cancellation=CancellationSignal(),
            update=lambda _: None,
            run_id=str(response.id),
        ),
        [
            DirectoryEntry(
                id="integration:1",
                name="Linear",
                description="",
                sample_tools=[],
                state=DirectoryState.NOT_CONNECTED,
                enabled_in_chat=False,
                available_in_chat=True,
                may_suggest_unprompted=True,
                integration_id=1,
            )
        ],
        [],
        proactive=True,
    )
    sync_chat_run__no_commit(db_session, run)
    db_session.commit()

    db_session.expire_all()
    cards = db_session.scalars(
        select(QuestionRequest)
        .where(QuestionRequest.chat_session_id == response.chat_session_id)
        .order_by(QuestionRequest.created_at, QuestionRequest.id)
    ).all()
    assert [
        (card.tool_call_id.startswith("call-"), card.outcome) for card in cards
    ] == [
        (True, QuestionOutcome.CANCELLED),
        (False, None),
    ]
    assert not ConnectTarget.model_validate(cards[1].questions[0]["connect"]).proactive
    assert run.status == ScheduledTaskRunStatus.FAILED
    assert run.error_detail == "Linear"


@pytest.mark.parametrize(
    "newer_status", [ScheduledTaskRunStatus.QUEUED, ScheduledTaskRunStatus.RUNNING]
)
def test_a_run_that_showed_a_connect_card_continues_once_the_owner_connects(
    db_session: Session,
    owner: User,
    cleanup: list[int],
    monkeypatch: pytest.MonkeyPatch,
    newer_status: ScheduledTaskRunStatus,
) -> None:
    """The run's agent offers the app on a card and finishes without it, so
    the run fails. A sign-in from the card starts the hidden follow-up turn in
    the run's chat, and the run takes its result."""
    task, integration = _broken_task(db_session, owner, cleanup)
    run = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.MANUAL_RUN_NOW,
    )
    db_session.commit()
    notice = f"{integration.name} is connected."
    suggest = ToolCall(
        id="c",
        name="suggest_plugins",
        arguments={
            "intent": "required",
            "plugin_ids": [f"integration:{integration.id}"],
        },
    )

    def generate(request: GenerationRequest, _: CancellationSignal) -> AssistantMessage:
        texts = [message.text for message in request.messages]
        if any(notice in text for text in texts):
            return AssistantMessage(content=[TextContent(text="Digest sent.")])
        if any(isinstance(m, ToolResultMessage) for m in request.messages):
            return AssistantMessage(content=[TextContent(text="Connect it first.")])
        return AssistantMessage(content=[suggest])

    model = ScriptedLLM(generate)
    monkeypatch.setattr(
        "onyx.chat.process_message.get_llm_for_persona", lambda **_: model
    )
    monkeypatch.setattr("onyx.chat.agent.CODE_MODE_ENABLED", False)

    run_scheduled_task_logic(run.id)

    db_session.expire_all()
    assert run.status == ScheduledTaskRunStatus.FAILED
    assert run.error_class == ScheduledTaskErrorClass.NEEDS_INTEGRATION
    assert run.error_detail == integration.name
    chat_session_id = run.chat_session_id
    assert chat_session_id is not None
    add_connection(
        db_session, integration, owner.id, ConnectionSecret(fields={"api_key": "mine"})
    )
    db_session.commit()

    # The offer's card stays open after the run's turn ended.
    [offer] = db_session.scalars(
        select(QuestionRequest).where(
            QuestionRequest.chat_session_id == chat_session_id
        )
    ).all()
    assert offer.outcome is None

    def connect() -> None:
        try:
            with get_session_with_current_tenant() as session:
                answer_questions(
                    offer.id,
                    ChatQuestionAnswersRequest(
                        answers=[
                            ToolQuestionAnswer(
                                question_id=CONNECT_QUESTION_ID,
                                option_labels=[CONNECTED_LABEL],
                            )
                        ]
                    ),
                    Request({"type": "http", "headers": []}),
                    owner,
                    session,
                )
        finally:
            assert chat_turn_work.wait_idle(timeout=30)

    # A newer run of the task is in flight: the sign-in waits for it to end.
    newer = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
        status=newer_status,
    )
    db_session.commit()
    # The check commits the session, as loading an MCP server's actions does;
    # the refused answer still leaves the card open.
    with (
        patch(
            "onyx.chat.connections.check_chat_can_use",
            side_effect=lambda *args: args[3].commit(),
        ),
        pytest.raises(OnyxError) as conflict,
    ):
        connect()
    assert conflict.value.error_code == OnyxErrorCode.INVALID_INPUT
    db_session.expire_all()
    assert run.status == ScheduledTaskRunStatus.FAILED
    assert offer.outcome is None
    newer.status = ScheduledTaskRunStatus.SUCCEEDED
    db_session.commit()

    connect()

    db_session.expire_all()
    assert _open_notifications(db_session, owner) == []
    sync_chat_run__no_commit(db_session, run)
    db_session.commit()
    db_session.expire_all()
    assert run.status == ScheduledTaskRunStatus.SUCCEEDED
    assert run.summary == "Digest sent."


@pytest.mark.parametrize("owner_turn", [False, True])
def test_a_sync_keeps_a_resumed_run_running_until_its_follow_up_starts(
    db_session: Session,
    owner: User,
    cleanup: list[int],
    monkeypatch: pytest.MonkeyPatch,
    owner_turn: bool,
) -> None:
    """A sign-in from the run's card puts the run in flight. Until the
    follow-up turn starts, the run's response is the one that showed the
    card, and a sync keeps the run running, also when the owner chatted in
    the run chat first, so the follow-up starts under the owner's turn. A
    follow-up that never starts lets the run end after the grace."""
    task, integration = _broken_task(db_session, owner, cleanup)
    run = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.MANUAL_RUN_NOW,
    )
    db_session.commit()
    suggest = ToolCall(
        id="c",
        name="suggest_plugins",
        arguments={
            "intent": "required",
            "plugin_ids": [f"integration:{integration.id}"],
        },
    )

    def generate(request: GenerationRequest, _: CancellationSignal) -> AssistantMessage:
        if any(isinstance(m, ToolResultMessage) for m in request.messages):
            return AssistantMessage(content=[TextContent(text="Connect it first.")])
        return AssistantMessage(content=[suggest])

    monkeypatch.setattr(
        "onyx.chat.process_message.get_llm_for_persona",
        lambda **_: ScriptedLLM(generate),
    )
    monkeypatch.setattr("onyx.chat.agent.CODE_MODE_ENABLED", False)
    run_scheduled_task_logic(run.id)
    db_session.expire_all()
    assert run.error_class == ScheduledTaskErrorClass.NEEDS_INTEGRATION
    add_connection(
        db_session, integration, owner.id, ConnectionSecret(fields={"api_key": "mine"})
    )
    db_session.commit()
    [offer] = db_session.scalars(
        select(QuestionRequest).where(
            QuestionRequest.chat_session_id == run.chat_session_id
        )
    ).all()
    if owner_turn:
        run_response = db_session.get_one(ChatMessage, offer.chat_message_id)
        owners = _owner_turn(db_session, run_response)
        assert owners.parent_message_id is not None
        run_response.latest_child_message_id = owners.parent_message_id
        db_session.get_one(
            ChatMessage, owners.parent_message_id
        ).latest_child_message_id = owners.id
        db_session.commit()

    # The follow-up turn does not start yet.
    with (
        patch("onyx.server.query_and_chat.chat_backend.dispatch_pending_chat_messages"),
        get_session_with_current_tenant() as session,
    ):
        answer_questions(
            offer.id,
            ChatQuestionAnswersRequest(
                answers=[
                    ToolQuestionAnswer(
                        question_id=CONNECT_QUESTION_ID,
                        option_labels=[CONNECTED_LABEL],
                    )
                ]
            ),
            Request({"type": "http", "headers": []}),
            owner,
            session,
        )
    db_session.expire_all()
    assert run.status == ScheduledTaskRunStatus.RUNNING

    sync_chat_run__no_commit(db_session, run)
    db_session.commit()
    db_session.expire_all()
    assert run.status == ScheduledTaskRunStatus.RUNNING

    offer.resolved_at = datetime.now(timezone.utc) - ANSWER_RESUME_GRACE * 2
    db_session.commit()
    sync_chat_run__no_commit(db_session, run)
    db_session.commit()
    db_session.expire_all()
    assert run.status == ScheduledTaskRunStatus.SUCCEEDED


def _needs_failed_run(
    db_session: Session, owner: User, *apps: tuple[int, str]
) -> tuple[ScheduledTaskRun, ChatMessage, list[UUID]]:
    """A run whose response ended after showing a needed card for each of
    `apps` (integration id, name)."""
    run, response = _run_with_response(
        db_session, _task(db_session, owner), RunStatus.COMPLETE, message="ok"
    )
    db_session.flush()
    cards, _ = offer_apps__no_commit(
        db_session,
        chat_session_id=response.chat_session_id,
        response_id=response.id,
        tool_call_id="offer",
        targets=[
            ConnectTarget(integration_id=integration_id, name=name)
            for integration_id, name in apps
        ],
    )
    db_session.commit()
    return run, response, [UUID(card) for card in cards]


def _owner_turn(db_session: Session, after: ChatMessage) -> ChatMessage:
    """The owner's message in the run chat and its response."""
    question = ChatMessage(
        chat_session_id=after.chat_session_id,
        parent_message_id=after.id,
        message="And the rest?",
        token_count=3,
        message_type=MessageType.USER,
    )
    db_session.add(question)
    db_session.flush()
    response = ChatMessage(
        chat_session_id=after.chat_session_id,
        parent_message_id=question.id,
        message="",
        token_count=3,
        message_type=MessageType.ASSISTANT,
        response_status=RunStatus.COMPLETE,
    )
    db_session.add(response)
    db_session.flush()
    return response


def _synced(db_session: Session, run: ScheduledTaskRun) -> ScheduledTaskRun:
    sync_chat_run__no_commit(db_session, run)
    db_session.commit()
    db_session.expire_all()
    return run


def test_a_run_records_a_need_whose_card_was_answered_not_now_before_the_sync(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
    nothing_signed_in: None,  # noqa: ARG001
) -> None:
    run, _, [card] = _needs_failed_run(db_session, owner, (11, "Linear"))
    resolve_question_requests__no_commit(
        db_session,
        QuestionOutcome.ANSWERED,
        question_request_ids=[card],
        answers=[
            {"question_id": CONNECT_QUESTION_ID, "option_labels": [NOT_CONNECTED_LABEL]}
        ],
    )
    db_session.commit()

    _synced(db_session, run)
    assert run.status == ScheduledTaskRunStatus.FAILED
    assert run.error_class == ScheduledTaskErrorClass.NEEDS_INTEGRATION
    assert run.missing_integration_ids == [11]


def test_a_run_records_a_need_whose_card_an_owner_turn_replaced_before_the_sync(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
    nothing_signed_in: None,  # noqa: ARG001
) -> None:
    run, response, _ = _needs_failed_run(db_session, owner, (11, "Linear"))
    offer_apps__no_commit(
        db_session,
        chat_session_id=response.chat_session_id,
        response_id=_owner_turn(db_session, response).id,
        tool_call_id="again",
        targets=[ConnectTarget(integration_id=11, name="Linear", proactive=True)],
    )
    db_session.commit()

    _synced(db_session, run)
    assert run.status == ScheduledTaskRunStatus.FAILED
    assert run.missing_integration_ids == [11]
    assert run.error_detail == "Linear"


def test_a_run_resumes_once_each_recorded_integration_works(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
    nothing_signed_in: None,  # noqa: ARG001
) -> None:
    """Owner turns and the owner's messages during a step do not change the
    record or the status; Connect resumes the run only once every recorded
    integration works, and clears the record."""
    run, response, _ = _needs_failed_run(
        db_session, owner, (11, "Linear"), (12, "Jira")
    )
    _synced(db_session, run)
    assert sorted(run.missing_integration_ids or []) == [11, 12]
    assert run.chat_session_id is not None
    chat_session_id = run.chat_session_id

    later = _owner_turn(db_session, response)
    item_id = str(uuid4())
    db_session.add(
        ChatResponseItem(
            id=item_id,
            chat_message_id=later.id,
            step_index=0,
            message=AssistantMessage(id=item_id, content=[TextContent(text="On it")]),
            inputs=[
                AcceptedChatInput(
                    id="owner", source=InputSource.HUMAN, content="Faster, please"
                )
            ],
            generation_status=ExecutionStatus.COMPLETE,
        )
    )
    db_session.commit()
    assert _synced(db_session, run).status == ScheduledTaskRunStatus.FAILED

    with patch(
        "onyx.db.scheduled_task.signed_in",
        side_effect=lambda integration_id, *_: integration_id == 11,
    ):
        resume_needs_integration_run__no_commit(db_session, chat_session_id, owner)
    db_session.commit()
    db_session.expire_all()
    assert run.status == ScheduledTaskRunStatus.FAILED
    assert sorted(run.missing_integration_ids or []) == [11, 12]

    with patch("onyx.db.scheduled_task.signed_in", return_value=True):
        resume_needs_integration_run__no_commit(db_session, chat_session_id, owner)
    db_session.commit()
    db_session.expire_all()
    assert run.status == ScheduledTaskRunStatus.RUNNING
    assert run.missing_integration_ids is None


def test_no_follow_up_starts_while_the_run_waits_for_recorded_integrations(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
    nothing_signed_in: None,  # noqa: ARG001
) -> None:
    """The owner connects one of two recorded integrations: the run stays
    failed, and no follow-up turn starts in its chat until the last one
    works and the run resumes."""
    run, response, [first, _] = _needs_failed_run(
        db_session, owner, (11, "Linear"), (12, "Jira")
    )
    response.time_sent = datetime.now(timezone.utc) - timedelta(minutes=5)
    db_session.commit()
    _synced(db_session, run)
    assert run.status == ScheduledTaskRunStatus.FAILED
    resolve_question_requests__no_commit(
        db_session,
        QuestionOutcome.ANSWERED,
        question_request_ids=[first],
        answers=[
            {"question_id": CONNECT_QUESTION_ID, "option_labels": [CONNECTED_LABEL]}
        ],
    )
    db_session.commit()
    assert not follow_up_due(db_session, response.id)

    assert run.chat_session_id is not None
    with patch("onyx.db.scheduled_task.signed_in", return_value=True):
        resume_needs_integration_run__no_commit(db_session, run.chat_session_id, owner)
    db_session.commit()
    db_session.expire_all()
    assert run.status == ScheduledTaskRunStatus.RUNNING
    assert follow_up_due(db_session, response.id)


def test_a_run_of_an_earlier_version_resumes_on_any_connect_answer(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    run, _ = _run_with_response(
        db_session, _task(db_session, owner), RunStatus.COMPLETE
    )
    mark_run_status(
        db_session=db_session,
        run_id=run.id,
        status=ScheduledTaskRunStatus.FAILED,
        error_class=ScheduledTaskErrorClass.NEEDS_INTEGRATION,
    )
    db_session.commit()
    assert run.missing_integration_ids is None
    assert run.chat_session_id is not None

    resume_needs_integration_run__no_commit(db_session, run.chat_session_id, owner)
    db_session.commit()
    db_session.expire_all()
    assert run.status == ScheduledTaskRunStatus.RUNNING


def _pause(db_session: Session, owner: User, task: ScheduledTask) -> None:
    operations.update_task(
        db_session, owner, task.id, TaskUpdate(status=ScheduledTaskStatus.PAUSED)
    )


def test_a_pause_between_the_fire_and_the_start_cancels_the_run(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner, due=True)
    [message] = _dispatch_with_fake_broker()
    [run] = _task_runs(db_session, task)
    assert run.status == ScheduledTaskRunStatus.QUEUED

    _pause(db_session, owner, task)
    run_scheduled_task_logic(UUID(message["kwargs"]["run_id"]))

    db_session.expire_all()
    assert run.status == ScheduledTaskRunStatus.CANCELLED
    assert run.error_class == ScheduledTaskErrorClass.USER_CANCELLED
    assert run.error_detail == "The automation was paused before the run started"
    assert run.chat_session_id is None


def test_a_fire_of_a_paused_task_does_not_start(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    """A pause that does not cancel the queued fire (a pause after five
    failed runs) still stops it at the start."""
    task = _task(db_session, owner)
    run = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
    )
    pause_scheduled_task__no_commit(db_session, task.id)
    db_session.commit()

    assert _start_run(run.id) is None

    db_session.expire_all()
    assert run.status == ScheduledTaskRunStatus.CANCELLED
    assert run.chat_session_id is None


def test_run_once_of_a_paused_task_starts(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner)
    _pause(db_session, owner, task)
    run = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.MANUAL_RUN_NOW,
    )
    db_session.commit()

    assert _start_run(run.id) is not None

    db_session.expire_all()
    assert run.status == ScheduledTaskRunStatus.RUNNING


def _blocked_by(db_session: Session, thread: threading.Thread) -> bool:
    """Wait until `thread` waits for a lock that this session holds."""
    deadline = time.monotonic() + 10
    while thread.is_alive() and time.monotonic() < deadline:
        if db_session.execute(
            text(
                "SELECT count(*) FROM pg_locks WHERE NOT granted "
                "AND pg_backend_pid() = ANY(pg_blocking_pids(pid))"
            )
        ).scalar_one():
            return True
        thread.join(timeout=0.1)
    return False


@pytest.mark.parametrize("delete", [False, True])
def test_a_start_waits_for_a_pause_or_delete_that_holds_the_task(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
    delete: bool,
) -> None:
    task = _task(db_session, owner)
    run = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
    )
    db_session.commit()
    # A pause or a delete holds the task; the run is still QUEUED.
    get_scheduled_task(
        db_session=db_session, task_id=task.id, user_id=owner.id, lock=True
    )
    if delete:
        task.deleted = True
    else:
        task.status = ScheduledTaskStatus.PAUSED
    db_session.flush()
    thread = threading.Thread(target=_start_run, args=(run.id,))
    thread.start()
    try:
        blocked = _blocked_by(db_session, thread)
    finally:
        db_session.commit()
        thread.join(timeout=10)

    assert blocked
    assert not thread.is_alive()
    db_session.expire_all()
    assert run.status == ScheduledTaskRunStatus.CANCELLED
    assert run.chat_session_id is None


def test_a_pause_cancels_a_parked_fire_and_leaves_other_runs(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner)
    parked, parked_response = _run_with_response(db_session, task, RunStatus.SUSPENDED)
    sync_chat_run__no_commit(db_session, parked)
    running, running_response = _run_with_response(db_session, task, RunStatus.RUNNING)
    manual = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.MANUAL_RUN_NOW,
    )
    db_session.commit()
    assert parked.status == ScheduledTaskRunStatus.AWAITING_APPROVAL

    _pause(db_session, owner, task)

    db_session.expire_all()
    assert parked.status == ScheduledTaskRunStatus.CANCELLED
    assert parked.error_class == ScheduledTaskErrorClass.USER_CANCELLED
    assert parked_response.response_status == RunStatus.CANCELLED
    assert parked_response.response_failure is not None
    assert parked_response.response_failure.message == "The automation was paused."
    assert _approval_notification_dismissed(db_session, owner, parked)
    assert running.status == ScheduledTaskRunStatus.RUNNING
    assert running_response.response_status == RunStatus.RUNNING
    assert manual.status == ScheduledTaskRunStatus.QUEUED


def test_a_delete_ends_every_pending_run(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner)
    parked, parked_response = _run_with_response(db_session, task, RunStatus.SUSPENDED)
    sync_chat_run__no_commit(db_session, parked)
    running, running_response = _run_with_response(db_session, task, RunStatus.RUNNING)
    queued = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.MANUAL_RUN_NOW,
    )
    db_session.commit()
    cache = get_cache_backend()
    # An executor runs the running response.
    cache.set(_owner_key(running_response.id), "{}", ex=60)
    try:
        operations.delete_task(db_session, owner, task.id)
        stop_requested = cache.exists(_stop_key(running_response.id))
    finally:
        cache.delete(_owner_key(running_response.id))
        cache.delete(_stop_key(running_response.id))

    db_session.expire_all()
    assert queued.status == ScheduledTaskRunStatus.CANCELLED
    assert queued.error_detail == "The automation was deleted before the run started"
    assert parked.status == ScheduledTaskRunStatus.CANCELLED
    assert parked_response.response_status == RunStatus.CANCELLED
    assert _approval_notification_dismissed(db_session, owner, parked)
    # The executor stops the response, then records the end.
    assert stop_requested
    assert running.status == ScheduledTaskRunStatus.RUNNING


def test_a_pause_cancels_a_fire_that_parked_before_its_status_followed(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner)
    run, response = _run_with_response(db_session, task, RunStatus.SUSPENDED)
    assert run.status == ScheduledTaskRunStatus.RUNNING

    _pause(db_session, owner, task)

    db_session.expire_all()
    assert run.status == ScheduledTaskRunStatus.CANCELLED
    assert response.response_status == RunStatus.CANCELLED


def test_a_repeated_pause_cancels_a_parked_fire(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    """The first Pause committed the task, then stopped before it cancelled
    the parked fire."""
    task = _task(db_session, owner)
    run, response = _run_with_response(db_session, task, RunStatus.SUSPENDED)
    sync_chat_run__no_commit(db_session, run)
    pause_scheduled_task__no_commit(db_session, task.id)
    db_session.commit()

    _pause(db_session, owner, task)

    db_session.expire_all()
    assert run.status == ScheduledTaskRunStatus.CANCELLED
    assert response.response_status == RunStatus.CANCELLED


def test_a_change_of_a_paused_task_does_not_cancel_its_runs(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner)
    run, _ = _run_with_response(db_session, task, RunStatus.SUSPENDED)
    sync_chat_run__no_commit(db_session, run)
    pause_scheduled_task__no_commit(db_session, task.id)
    db_session.commit()

    operations.update_task(db_session, owner, task.id, TaskUpdate(name="Renamed"))

    db_session.expire_all()
    assert run.status == ScheduledTaskRunStatus.AWAITING_APPROVAL


def test_the_sweep_cancels_parked_runs_that_a_pause_or_delete_missed(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    paused = _task(db_session, owner)
    paused_fire, paused_response = _run_with_response(
        db_session, paused, RunStatus.SUSPENDED
    )
    manual, _ = _run_with_response(db_session, paused, RunStatus.SUSPENDED)
    manual.trigger_source = ScheduledTaskTriggerSource.MANUAL_RUN_NOW
    deleted = _task(db_session, owner)
    deleted_run, deleted_response = _run_with_response(
        db_session, deleted, RunStatus.SUSPENDED
    )
    active = _task(db_session, owner)
    active_run, _ = _run_with_response(db_session, active, RunStatus.SUSPENDED)
    for run in (paused_fire, manual, deleted_run, active_run):
        sync_chat_run__no_commit(db_session, run)
    pause_scheduled_task__no_commit(db_session, paused.id)
    deleted.deleted = True
    db_session.commit()

    cleanup_stuck_scheduled_runs.run(
        tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE  # ty: ignore[invalid-argument-type]
    )

    db_session.expire_all()
    assert paused_fire.status == ScheduledTaskRunStatus.CANCELLED
    assert paused_fire.error_class == ScheduledTaskErrorClass.USER_CANCELLED
    assert paused_response.response_failure is not None
    assert paused_response.response_failure.message == "The automation was paused."
    assert deleted_run.status == ScheduledTaskRunStatus.CANCELLED
    assert deleted_response.response_failure is not None
    assert deleted_response.response_failure.message == "The automation was deleted."
    assert manual.status == ScheduledTaskRunStatus.AWAITING_APPROVAL
    assert active_run.status == ScheduledTaskRunStatus.AWAITING_APPROVAL


def test_a_late_pause_of_a_resumed_task_cancels_nothing(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    """The Pause commits, a Resume and a new fire that parks come next, then
    the Pause cancels its parked fires."""
    task = _task(db_session, owner)
    run, _ = _run_with_response(db_session, task, RunStatus.SUSPENDED)
    sync_chat_run__no_commit(db_session, run)
    db_session.commit()

    operations._cancel_parked_fires(db_session, owner, task.id)

    db_session.expire_all()
    assert run.status == ScheduledTaskRunStatus.AWAITING_APPROVAL


def test_a_failure_does_not_wait_to_pause_a_task_that_another_session_holds(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner)
    with get_session_with_current_tenant() as other:
        get_scheduled_task(
            db_session=other, task_id=task.id, user_id=owner.id, lock=True
        )
        assert not pause_scheduled_task__no_commit(db_session, task.id)
        db_session.rollback()
        other.rollback()

    assert pause_scheduled_task__no_commit(db_session, task.id)
    db_session.commit()
    db_session.expire_all()
    assert task.status == ScheduledTaskStatus.PAUSED


def test_the_sweep_leaves_a_parked_fire_of_a_task_that_a_resume_holds(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner)
    run, _ = _run_with_response(db_session, task, RunStatus.SUSPENDED)
    sync_chat_run__no_commit(db_session, run)
    pause_scheduled_task__no_commit(db_session, task.id)
    db_session.commit()
    # A Resume holds the task.
    get_scheduled_task(
        db_session=db_session, task_id=task.id, user_id=owner.id, lock=True
    )
    task.status = ScheduledTaskStatus.ACTIVE
    db_session.flush()

    cleanup_stuck_scheduled_runs.run(
        tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE  # ty: ignore[invalid-argument-type]
    )

    db_session.commit()
    db_session.expire_all()
    assert run.status == ScheduledTaskRunStatus.AWAITING_APPROVAL


def test_a_connect_answer_locks_the_task_before_the_run(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    """A start that holds the task waits for the run; the Connect answer
    must not hold that run while it waits for the task."""
    task = _task(db_session, owner)
    run = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
        status=ScheduledTaskRunStatus.FAILED,
    )
    chat = create_chat_session(
        db_session,
        description=task.name,
        user_id=owner.id,
        persona_id=DEFAULT_PERSONA_ID,
    )
    run.chat_session_id = chat.id
    run.error_class = ScheduledTaskErrorClass.NEEDS_INTEGRATION
    db_session.commit()
    lock_task_of_run(db_session, run.id)

    def answer() -> None:
        with get_session_with_current_tenant() as other:
            resume_needs_integration_run__no_commit(other, chat.id, owner)
            other.rollback()

    thread = threading.Thread(target=answer)
    thread.start()
    try:
        blocked = _blocked_by(db_session, thread)
        with get_session_with_current_tenant() as probe:
            probe.execute(text("SET LOCAL lock_timeout = '1s'"))
            get_run(db_session=probe, run_id=run.id, for_update=True)
            probe.rollback()
    finally:
        db_session.commit()
        thread.join(timeout=10)

    assert blocked
    assert not thread.is_alive()


def test_a_connect_answer_does_not_resume_a_run_of_a_deleted_task(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    run, _, _ = _needs_failed_run(db_session, owner, (11, "Linear"))
    sync_chat_run__no_commit(db_session, run)
    db_session.commit()
    assert run.status == ScheduledTaskRunStatus.FAILED
    assert run.chat_session_id is not None
    operations.delete_task(db_session, owner, run.task_id)

    with patch("onyx.db.scheduled_task.signed_in", return_value=True):
        resume_needs_integration_run__no_commit(db_session, run.chat_session_id, owner)
    db_session.commit()

    db_session.expire_all()
    assert run.status == ScheduledTaskRunStatus.FAILED


def test_a_stop_that_fails_does_not_block_the_delete(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner)
    run, _ = _run_with_response(db_session, task, RunStatus.RUNNING)

    with patch(
        "onyx.scheduled_tasks.cancel.stop_response",
        side_effect=RuntimeError("cache down"),
    ):
        operations.delete_task(db_session, owner, task.id)

    db_session.expire_all()
    assert task.deleted
    assert run.status == ScheduledTaskRunStatus.RUNNING


def test_a_run_end_is_recorded_once(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner)
    with patch("onyx.db.scheduled_task.record_run_end_after_commit") as record_run_end:
        run = insert_run(
            db_session=db_session,
            task_id=task.id,
            trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
        )
        for status in (
            ScheduledTaskRunStatus.RUNNING,
            ScheduledTaskRunStatus.AWAITING_APPROVAL,
            ScheduledTaskRunStatus.SUCCEEDED,
            ScheduledTaskRunStatus.SUCCEEDED,
        ):
            mark_run_status(db_session=db_session, run_id=run.id, status=status)
        skipped = insert_run(
            db_session=db_session,
            task_id=task.id,
            trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
            status=ScheduledTaskRunStatus.SKIPPED,
        )
        db_session.commit()

    assert [call.args for call in record_run_end.call_args_list] == [
        (
            db_session,
            run,
            ScheduledTaskRunStatus.AWAITING_APPROVAL,
            POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
        ),
        (db_session, skipped, None, POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE),
    ]


def test_a_run_end_is_recorded_after_commit_and_not_after_rollback(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner)
    run = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
    )
    db_session.commit()
    with patch(
        "onyx.server.metrics.scheduled_task_metrics.record_run_end"
    ) as record_run_end:
        mark_run_status(
            db_session=db_session, run_id=run.id, status=ScheduledTaskRunStatus.FAILED
        )
        assert not record_run_end.called
        db_session.rollback()
        db_session.commit()
        assert not record_run_end.called

        mark_run_status(
            db_session=db_session,
            run_id=run.id,
            status=ScheduledTaskRunStatus.CANCELLED,
        )
        db_session.commit()

    [call] = record_run_end.call_args_list
    assert call.args[0].run_id == run.id
    assert call.args[0].status == ScheduledTaskRunStatus.CANCELLED


def test_a_savepoint_passes_its_run_ends_to_the_outer_commit(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner)
    kept, dropped, outer = (
        insert_run(
            db_session=db_session,
            task_id=task.id,
            trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
        )
        for _ in range(3)
    )
    db_session.commit()

    def _fail(run: ScheduledTaskRun) -> None:
        mark_run_status(
            db_session=db_session, run_id=run.id, status=ScheduledTaskRunStatus.FAILED
        )

    with patch(
        "onyx.server.metrics.scheduled_task_metrics.record_run_end"
    ) as record_run_end:
        _fail(outer)
        with db_session.begin_nested():
            _fail(kept)
        with pytest.raises(RuntimeError), db_session.begin_nested():
            _fail(dropped)
            raise RuntimeError("roll back the savepoint")
        assert not record_run_end.called
        db_session.commit()

    assert {call.args[0].run_id for call in record_run_end.call_args_list} == {
        outer.id,
        kept.id,
    }


def test_a_run_start_observes_the_lag_from_its_fire_time(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner)
    run = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
    )
    db_session.commit()
    fire_at = datetime.now(timezone.utc) - timedelta(minutes=10)

    with patch("onyx.scheduled_tasks.executor.observe_dispatch_lag") as observe:
        assert _start_run(run.id, fire_at) is not None

    [(observed_run, observed_fire_at, started_at)] = [
        call.args for call in observe.call_args_list
    ]
    assert observed_run.id == run.id
    assert observed_fire_at == fire_at
    assert started_at - fire_at >= timedelta(minutes=10)


@pytest.mark.parametrize("with_header", [True, False])
def test_the_executor_task_reads_the_fire_time_from_a_header(
    with_header: bool,
) -> None:
    run_id = uuid4()
    fire_at = datetime.now(timezone.utc) - timedelta(minutes=10)

    with patch("onyx.scheduled_tasks.executor.run_scheduled_task_logic") as run_logic:
        run_scheduled_task.apply(
            kwargs={
                "run_id": str(run_id),
                "tenant_id": POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
            },
            headers={FIRE_AT_HEADER: fire_at.isoformat()} if with_header else None,
        )

    run_logic.assert_called_once_with(run_id, fire_at if with_header else None)


def test_the_dispatcher_samples_the_oldest_queued_run(
    db_session: Session,
    owner: User,
    cleanup: list[int],  # noqa: ARG001
) -> None:
    task = _task(db_session, owner)
    run = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
    )
    run.started_at = datetime(2000, 1, 1, tzinfo=timezone.utc)
    db_session.commit()

    with patch(
        "onyx.background.celery.tasks.scheduled_tasks.tasks.record_oldest_queued"
    ) as record:
        _dispatch_with_fake_broker()

    record.assert_called_once_with(
        POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE, run.started_at
    )
