"""Scheduled task operations of a task owner. The HTTP API
(server/features/scheduled_tasks/api.py) and the agent tools
(tools/tool_implementations/scheduled_tasks) call them. Each operation
commits its own change and raises OnyxError."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from onyx.background.celery.versioned_apps.client import app as celery_app
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    ScheduledTaskRunStatus,
    ScheduledTaskStatus,
    ScheduledTaskTriggerSource,
)
from onyx.db.integration_policy import list_task_integration_links
from onyx.db.models import ScheduledTask, ScheduledTaskRun, User
from onyx.db.scheduled_task import (
    clip_summary,
    create_scheduled_task,
    get_scheduled_task,
    has_in_flight_run_for_task,
    insert_run,
    latest_runs_for_tasks,
    list_scheduled_tasks_for_user,
    soft_delete_scheduled_task,
    unread_run_counts_for_user,
    update_scheduled_task,
)
from onyx.db.skill import list_chat_skills
from onyx.db.users import fetch_user_by_id
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.connection_models import ConnectionState
from onyx.integrations.craft import list_task_integration_views
from onyx.integrations.models import ActionSettings, EffectivePolicy
from onyx.integrations.policy import parse_action_settings, with_link
from onyx.microvm.availability import sandbox_tools_available
from onyx.scheduled_tasks.enqueue import send_scheduled_run
from onyx.scheduled_tasks.models import (
    TASK_PROMPT_MAX_CHARS,
    ApprovalIntegration,
    ApprovalSkill,
    CalendarSchedule,
    EditorSchedule,
    RunNowResponse,
    RunSummary,
    ScheduledTaskCreateApproval,
    ScheduledTaskDetail,
    ScheduledTaskListItem,
    ScheduledTaskResumeApproval,
    TaskCreate,
    TaskUpdate,
)
from onyx.scheduled_tasks.schedule import (
    EditorMode,
    calendar_schedule_rrule,
    compile_to_rrule,
    decode_editor_state,
    describe_rrule,
    dispatch_fire,
    next_fires,
    rrule_to_cron,
    validate_rrule,
)
from onyx.server.features.scheduled_tasks.models import TaskIntegrationView
from onyx.tools.models import IntegrationLinkConfiguration
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

# The number of next fires in a task's detail and approval card.
NEXT_RUNS_PREVIEW_COUNT = 3


def _base_fields(
    task: ScheduledTask, last_run: ScheduledTaskRun | None
) -> dict[str, Any]:
    # Users see the fire of the next run: the fire that the stored dispatch
    # time stands for, or for a paused task the next fire after now.
    next_run: datetime | None = None
    if task.next_run_at is not None:
        next_run = dispatch_fire(task.rrule, task.timezone, task.next_run_at, task.id)
    elif task.status == ScheduledTaskStatus.PAUSED:
        next_run = next(
            iter(next_fires(task.rrule, task.timezone, datetime.now(tz=UTC), 1)), None
        )
    return {
        "id": str(task.id),
        "name": task.name,
        "human_readable_schedule": describe_rrule(task.rrule, task.timezone),
        "rrule": task.rrule,
        "timezone": task.timezone,
        "cron_expression": rrule_to_cron(task.rrule),
        "editor_mode": task.editor_mode,
        "editor_state": decode_editor_state(task.rrule, task.editor_mode),
        "prompt": task.prompt,
        "status": task.status,
        "next_run_at": next_run,
        "last_run": RunSummary.from_model(last_run) if last_run is not None else None,
        "created_at": task.created_at,
        "updated_at": task.updated_at,
    }


def _detail(db_session: Session, task: ScheduledTask) -> ScheduledTaskDetail:
    fields = _base_fields(
        task, latest_runs_for_tasks(db_session, [task.id]).get(task.id)
    )
    next_run: datetime | None = fields["next_run_at"]
    return ScheduledTaskDetail(
        **fields,
        next_runs=[
            next_run,
            *next_fires(
                task.rrule, task.timezone, next_run, NEXT_RUNS_PREVIEW_COUNT - 1
            ),
        ]
        if next_run is not None
        else [],
        integrations=[
            IntegrationLinkConfiguration(
                integration_id=link.integration_id,
                action_settings=parse_action_settings(link.action_settings),
            )
            for link in list_task_integration_links(db_session, task.id)
        ],
    )


def _new_task_integrations(
    db_session: Session, user: User
) -> list[tuple[TaskIntegrationView, ActionSettings]]:
    """The integrations that a new task gets, with their settings: each one
    of the new-task catalog that a run can use, with inherited actions."""
    return [
        (view, view.action_settings)
        for view in list_task_integration_views(db_session, user, None)
        if view.action_settings is not None and view.runnable
    ]


def create_task(
    db_session: Session, user: User, request: TaskCreate
) -> ScheduledTaskDetail:
    """Create a task of `user`. A request with no integrations gets the
    integrations of a new task. `run_immediately` also starts a run; it
    does not change the next fire."""
    task = create_scheduled_task(
        db_session=db_session,
        user_id=user.id,
        name=request.name,
        prompt=request.prompt,
        rrule=request.rrule,
        timezone=request.timezone,
        editor_mode=request.editor_mode,
        status=request.status,
        integrations=(
            request.integrations
            if request.integrations is not None
            else [
                IntegrationLinkConfiguration(
                    integration_id=view.id, action_settings=settings
                )
                for view, settings in _new_task_integrations(db_session, user)
            ]
        ),
    )
    if request.run_immediately:
        run = insert_run(
            db_session=db_session,
            task_id=task.id,
            trigger_source=ScheduledTaskTriggerSource.MANUAL_RUN_NOW,
            status=ScheduledTaskRunStatus.QUEUED,
        )
        db_session.commit()
        # The worker reads the committed run row.
        send_scheduled_run(celery_app, run.id, get_current_tenant_id())
    else:
        db_session.commit()
    db_session.refresh(task)
    return _detail(db_session, task)


def list_tasks(db_session: Session, user: User) -> list[ScheduledTaskListItem]:
    """The tasks of `user`, newest first, each with its latest run."""
    tasks = list_scheduled_tasks_for_user(db_session=db_session, user_id=user.id)
    unviewed = unread_run_counts_for_user(db_session=db_session, user_id=user.id)
    last_runs = latest_runs_for_tasks(db_session, [task.id for task in tasks])
    return [
        ScheduledTaskListItem(
            **_base_fields(task, last_runs.get(task.id)),
            unviewed_run_count=unviewed.get(task.id, 0),
        )
        for task in tasks
    ]


def get_task(db_session: Session, user: User, task_id: UUID) -> ScheduledTaskDetail:
    """One task of `user` with its latest run and next fires."""
    return _detail(
        db_session,
        get_scheduled_task(db_session=db_session, task_id=task_id, user_id=user.id),
    )


def _updated_schedule(
    task: ScheduledTask, request: TaskUpdate, now: datetime
) -> tuple[str | None, str | None, EditorMode | None]:
    """The rule, the time zone and the editor mode that `request` gives
    `task`; None keeps each. A new schedule compiles in the request's time
    zone, else in the task's; a TZID of a calendar schedule sets it.

    Raises ValueError for a calendar schedule with no supported rule."""
    timezone = request.timezone
    if isinstance(request.schedule, EditorSchedule):
        timezone = timezone or task.timezone
        return (
            compile_to_rrule(request.schedule.payload, timezone, now),
            timezone,
            request.schedule.mode,
        )
    if isinstance(request.schedule, CalendarSchedule):
        rrule, timezone = calendar_schedule_rrule(
            request.schedule.text, timezone or task.timezone, now
        )
        # The advanced editor shows the cron of a rule that has one.
        return rrule, timezone, "advanced"
    return None, timezone, None


def update_task(
    db_session: Session, user: User, task_id: UUID, request: TaskUpdate
) -> ScheduledTaskDetail:
    """Apply a partial update (`_updated_schedule`). A new prompt has at
    most TASK_PROMPT_MAX_CHARS characters; a task saved before the limit
    keeps its longer prompt."""
    task = get_scheduled_task(
        db_session=db_session, task_id=task_id, user_id=user.id, lock=True
    )
    if (
        request.prompt is not None
        and len(request.prompt) > TASK_PROMPT_MAX_CHARS
        and request.prompt != task.prompt.strip()
    ):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"The prompt can have at most {TASK_PROMPT_MAX_CHARS} characters",
        )
    now = datetime.now(tz=UTC)
    try:
        rrule, timezone, editor_mode = _updated_schedule(task, request, now)
    except ValueError as e:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, str(e)) from e
    task = update_scheduled_task(
        db_session=db_session,
        task=task,
        user=user,
        name=request.name,
        prompt=request.prompt,
        rrule=rrule,
        timezone=timezone,
        editor_mode=editor_mode,
        status=request.status,
        integrations=request.integrations,
        now=now,
    )
    db_session.commit()
    db_session.refresh(task)
    return _detail(db_session, task)


def delete_task(db_session: Session, user: User, task_id: UUID) -> None:
    """Soft-delete a task; the task keeps its runs. A task that is deleted
    already stays deleted."""
    soft_delete_scheduled_task(db_session=db_session, task_id=task_id, user_id=user.id)
    db_session.commit()


def run_task_now(db_session: Session, user: User, task_id: UUID) -> RunNowResponse:
    """Start a run now, also of a paused task. The next fire does not change.

    Raises OnyxError(CONFLICT) while a run is queued or running.
    """
    # The task row lock serializes run-now calls, so only one run starts.
    task = get_scheduled_task(
        db_session=db_session, task_id=task_id, user_id=user.id, lock=True
    )
    if has_in_flight_run_for_task(db_session=db_session, task_id=task.id):
        raise OnyxError(
            OnyxErrorCode.CONFLICT, "A run of this task is already in progress"
        )
    run = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.MANUAL_RUN_NOW,
        status=ScheduledTaskRunStatus.QUEUED,
    )
    db_session.commit()
    if not send_scheduled_run(celery_app, run.id, get_current_tenant_id()):
        raise OnyxError(
            OnyxErrorCode.SERVICE_UNAVAILABLE,
            "The run could not be started. Try again later.",
        )
    return RunNowResponse(run_id=str(run.id), status=run.status)


def _approval_lists(
    db_session: Session, user: User, task_id: UUID | None
) -> tuple[list[ApprovalIntegration] | None, list[ApprovalSkill] | None]:
    """The integrations of the task (of a new task when `task_id` is None),
    each with the number of its actions that run, ask and are blocked under
    the task's settings, and the skills that its runs get. A lookup that
    fails gives None for its list."""
    integrations: list[ApprovalIntegration] | None = None
    skills: list[ApprovalSkill] | None = None
    try:
        views = (
            _new_task_integrations(db_session, user)
            if task_id is None
            else [
                (view, view.action_settings)
                for view in list_task_integration_views(db_session, user, task_id)
                if view.enabled and view.runnable and view.action_settings is not None
            ]
        )
        found: list[ApprovalIntegration] = []
        for view, settings in views:
            policies = Counter(
                with_link(
                    action.integration_policy,
                    action.locked,
                    settings.value_for(action.key),
                )
                for action in view.actions
            )
            found.append(
                ApprovalIntegration(
                    id=view.id,
                    name=view.name,
                    app_type=view.app_type,
                    needs_sign_in=view.status.state
                    in (ConnectionState.NOT_CONNECTED, ConnectionState.NEEDS_RECONNECT),
                    allowed=policies[EffectivePolicy.ALLOW],
                    ask=policies[EffectivePolicy.ASK],
                    blocked=policies[EffectivePolicy.BLOCKED],
                )
            )
        integrations = found
        # The skills of a run, as its chat turn reads them.
        skills = [
            ApprovalSkill(
                # A built-in's version is its Skill row; a custom skill is its
                # plugin.
                id=skill.version_id if skill.plugin_id is None else skill.plugin_id,
                source="builtin" if skill.plugin_id is None else "custom",
                name=skill.name,
                description=clip_summary(skill.short_description or skill.description)
                or None,
            )
            for skill in list_chat_skills(
                db_session, user, with_sandbox=sandbox_tools_available()
            )
        ]
    except Exception:
        logger.exception("scheduled_task_approval_lookup_failed")
    return integrations, skills


def _approval_schedule(rrule: str, timezone: str, editor_mode: str) -> dict[str, Any]:
    """The schedule fields of an approval card. `rrule` is valid."""
    return {
        "schedule": describe_rrule(rrule, timezone),
        "timezone": timezone,
        "editor_state": decode_editor_state(rrule, editor_mode),
        "next_runs": next_fires(
            rrule, timezone, datetime.now(tz=UTC), NEXT_RUNS_PREVIEW_COUNT
        ),
    }


def create_approval(user_id: UUID, request: TaskCreate) -> ScheduledTaskCreateApproval:
    """What the user approves for a new task of an agent: the task, its next
    fires, the integrations that it gets (`_new_task_integrations`) and the
    skills that its runs get. The rule of `request` is valid
    (schedule.validate_rrule). A lookup that fails gives None for its list;
    it does not raise."""
    integrations: list[ApprovalIntegration] | None = None
    skills: list[ApprovalSkill] | None = None
    try:
        with get_session_with_current_tenant() as db_session:
            user = fetch_user_by_id(db_session, user_id)
            if user is None:
                raise ValueError(f"User {user_id} not found")
            integrations, skills = _approval_lists(db_session, user, None)
    except Exception:
        logger.exception("scheduled_task_approval_lookup_failed")
    return ScheduledTaskCreateApproval(
        name=request.name,
        prompt=request.prompt,
        **_approval_schedule(request.rrule, request.timezone, request.editor_mode),
        integrations=integrations,
        skills=skills,
    )


def resume_approval(
    user_id: UUID, task_id: UUID, request: TaskUpdate
) -> ScheduledTaskResumeApproval | None:
    """What the user approves for an agent's update that turns a paused task
    of the user on: the task with the values that the update gives it, its
    next fires, its integrations and the skills that its runs get. None when
    the update does not turn a paused task of the user on, or does not give a
    valid schedule (the update then fails or needs no approval).

    Raises for a failed database read."""
    if request.status != ScheduledTaskStatus.ACTIVE:
        return None
    with get_session_with_current_tenant() as db_session:
        user = fetch_user_by_id(db_session, user_id)
        if user is None:
            return None
        try:
            task = get_scheduled_task(
                db_session=db_session, task_id=task_id, user_id=user.id
            )
        except OnyxError:
            return None
        if task.status != ScheduledTaskStatus.PAUSED:
            return None
        now = datetime.now(tz=UTC)
        try:
            rrule, timezone, editor_mode = _updated_schedule(task, request, now)
            timezone = timezone or task.timezone
            rrule = validate_rrule(rrule or task.rrule, timezone, now)
        except ValueError:
            return None
        integrations, skills = _approval_lists(db_session, user, task.id)
        return ScheduledTaskResumeApproval(
            task_id=str(task.id),
            name=request.name or task.name,
            prompt=request.prompt or task.prompt,
            **_approval_schedule(rrule, timezone, editor_mode or task.editor_mode),
            integrations=integrations,
            skills=skills,
        )
