"""Scheduled task operations of a task owner. The HTTP API
(server/features/scheduled_tasks/api.py) and the agent tools
(tools/tool_implementations/scheduled_tasks) call them. Each operation
commits its own change and raises OnyxError."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.orm import Session

from onyx.background.celery.versioned_apps.client import app as celery_app
from onyx.chat.mention_models import PromptMention
from onyx.configs.app_configs import SCHEDULED_TASK_MIN_INTERVAL_MINUTES
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    ScheduledTaskErrorClass,
    ScheduledTaskRunStatus,
    ScheduledTaskStatus,
    ScheduledTaskTriggerSource,
)
from onyx.db.hosted_page import (
    get_automation_page_names,
    require_hosted_pages,
    user_can_edit_hosted_page,
)
from onyx.db.integration_policy import (
    delete_removed_integration__no_commit,
    list_task_link_settings,
)
from onyx.db.models import ScheduledTask, ScheduledTaskRun, User
from onyx.db.scheduled_task import (
    clip_summary,
    create_scheduled_task,
    get_scheduled_task,
    has_in_flight_run_for_task,
    insert_run,
    latest_runs_for_tasks,
    list_chat_runs_in_flight,
    list_scheduled_tasks_for_user,
    page_is_gone,
    soft_delete_scheduled_task,
    unread_run_counts_for_user,
    update_scheduled_task,
)
from onyx.db.skill import list_chat_skills
from onyx.db.users import fetch_user_by_id
from onyx.db.utils import UNSET
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.connection_models import ConnectionState
from onyx.integrations.craft import (
    list_task_integration_views,
    task_integration_problems,
)
from onyx.integrations.models import ActionSettings
from onyx.microvm.availability import sandbox_tools_available
from onyx.scheduled_tasks.cancel import (
    TASK_PAUSED_FAILURE,
    cancel_parked_runs__no_commit,
    stop_runs_of_deleted_task__no_commit,
)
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
    SchedulePreview,
    TaskCreate,
    TaskPage,
    TaskUpdate,
)
from onyx.scheduled_tasks.schedule import (
    EDITOR_PAYLOAD_MODELS,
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
from onyx.server.settings.store import load_hosted_pages_enabled
from onyx.skills.built_in import skills_for_tools
from onyx.tools.models import IntegrationLinkConfiguration
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

NEXT_RUNS_PREVIEW_COUNT = 3

PAGE_NOT_FOUND_MESSAGE = (
    "The artifact was not found. Choose a published artifact that you can edit."
)
PAGE_GONE_MESSAGE = (
    "This automation's artifact is gone, or you can no longer edit it. Choose "
    "another artifact, or remove the artifact from the automation, and try again."
)
PAGES_OFF_MESSAGE = (
    "Published artifacts are turned off, so this automation cannot run. It runs "
    "again when an admin turns them on."
)


def _require_editable_page(
    db_session: Session, user: User, page_id: UUID | None
) -> None:
    """For a save that gives a task the page `page_id`. Raises
    OnyxError(FEATURE_DISABLED) while hosted pages are off, and
    OnyxError(INVALID_INPUT) for a page that `user` cannot edit."""
    if page_id is None:
        return
    require_hosted_pages()
    if not user_can_edit_hosted_page(db_session, page_id, user):
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, PAGE_NOT_FOUND_MESSAGE)


def _require_runnable_page(
    db_session: Session, user: User, page_id: UUID | None
) -> None:
    """For a run or a resume by hand of a task of `user` that names the page
    `page_id`. Raises OnyxError(FEATURE_DISABLED) while hosted pages are off,
    when the task starts no run, and OnyxError(INVALID_INPUT) for a page that
    is gone."""
    if page_id is None:
        return
    if not load_hosted_pages_enabled():
        raise OnyxError(OnyxErrorCode.FEATURE_DISABLED, PAGES_OFF_MESSAGE)
    if page_is_gone(db_session, user.id, page_id):
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, PAGE_GONE_MESSAGE)


def _task_pages(
    db_session: Session, user_id: UUID, tasks: list[ScheduledTask]
) -> dict[UUID, TaskPage]:
    """The page of each task of the user that names one, by task, read in
    one query."""
    page_ids: dict[UUID, UUID] = {}
    for task in tasks:
        if task.page_id is not None:
            page_ids[task.id] = task.page_id
    names = get_automation_page_names(db_session, user_id, set(page_ids.values()))
    return {
        task_id: TaskPage(
            artifact_id=page_id, name=names.get(page_id), available=page_id in names
        )
        for task_id, page_id in page_ids.items()
    }


def _base_fields(
    task: ScheduledTask, last_run: ScheduledTaskRun | None, page: TaskPage | None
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
        "mentions": task.mentions,
        "status": task.status,
        "next_run_at": next_run,
        "last_run": RunSummary.from_model(last_run) if last_run is not None else None,
        "page": page,
        "created_at": task.created_at,
        "updated_at": task.updated_at,
    }


def _detail(db_session: Session, task: ScheduledTask) -> ScheduledTaskDetail:
    fields = _base_fields(
        task,
        latest_runs_for_tasks(db_session, [task.id]).get(task.id),
        _task_pages(db_session, task.user_id, [task]).get(task.id),
    )
    next_run: datetime | None = fields["next_run_at"]
    return ScheduledTaskDetail(
        **fields,
        integration_problems=task_integration_problems(
            db_session, task.user, [task.id]
        )[task.id],
        next_runs=[
            next_run,
            *next_fires(
                task.rrule, task.timezone, next_run, NEXT_RUNS_PREVIEW_COUNT - 1
            ),
        ]
        if next_run is not None
        else [],
        pending_dispatch_at=task.next_run_at,
        integrations=[
            IntegrationLinkConfiguration(
                integration_id=integration_id, action_settings=settings
            )
            for integration_id, settings in list_task_link_settings(
                db_session, task.id
            ).items()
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


def _mentions_in_prompt(
    prompt: str, mentions: list[PromptMention]
) -> list[PromptMention]:
    """The mentions whose `/name` the prompt holds as a whole word, as
    `web/src/lib/chat/mentions.ts:wordMentions` reads it: a prompt edit that
    removes the name also removes the pick. Longer names match first, so
    `/review-weekly` keeps no `/review` pick. Chinese, Japanese and Korean put
    no space between words, so their text can touch a name."""
    names = sorted({m.name for m in mentions if m.name}, key=len, reverse=True)
    word = "|".join(map(re.escape, names))
    held = re.findall(
        rf"(?<![^\s(\[{{\"'\u0080-\U0010ffff])/({word})"
        r"(?=$|[\s.,;:!?)\]}\"'”’。、，．！？；：）」』】]|(?<=[!-~])[^\x00-\x7f])",
        prompt,
    )
    return [mention for mention in mentions if mention.name and mention.name in held]


def create_task(
    db_session: Session, user: User, request: TaskCreate
) -> ScheduledTaskDetail:
    """Create a task of `user`. A request with no integrations gets the
    integrations of a new task. `run_immediately` also starts a run; it
    does not change the next fire."""
    _require_editable_page(db_session, user, request.page_id)
    task = create_scheduled_task(
        db_session=db_session,
        user_id=user.id,
        name=request.name,
        prompt=request.prompt,
        mentions=_mentions_in_prompt(request.prompt, request.mentions),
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
        page_id=request.page_id,
    )
    if request.run_immediately:
        run = insert_run(
            db_session=db_session,
            task_id=task.id,
            trigger_source=ScheduledTaskTriggerSource.MANUAL_RUN_NOW,
            status=ScheduledTaskRunStatus.QUEUED,
        )
        db_session.commit()
        send_scheduled_run(celery_app, run.id, get_current_tenant_id())
    else:
        db_session.commit()
    db_session.refresh(task)
    return _detail(db_session, task)


def list_tasks(db_session: Session, user: User) -> list[ScheduledTaskListItem]:
    """The tasks of `user`, newest first, each with its latest run."""
    tasks = list_scheduled_tasks_for_user(db_session=db_session, user_id=user.id)
    unviewed = unread_run_counts_for_user(db_session=db_session, user_id=user.id)
    task_ids = [task.id for task in tasks]
    last_runs = latest_runs_for_tasks(db_session, task_ids)
    pages = _task_pages(db_session, user.id, tasks)
    return [
        ScheduledTaskListItem(
            **_base_fields(task, last_runs.get(task.id), pages.get(task.id)),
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
        return rrule, timezone, "advanced"
    return None, timezone, None


def update_task(
    db_session: Session,
    user: User,
    task_id: UUID,
    request: TaskUpdate,
) -> ScheduledTaskDetail:
    """Apply a partial update (`_updated_schedule`). A new prompt has at
    most TASK_PROMPT_MAX_CHARS characters; a task saved before the limit
    keeps its longer prompt. A new page must be one that `user` can edit,
    and a task does not resume while its page is gone or hosted pages are
    off."""
    task = get_scheduled_task(
        db_session=db_session, task_id=task_id, user_id=user.id, lock=True
    )
    changes_page = "page_id" in request.model_fields_set
    page_id = request.page_id if changes_page else task.page_id
    if page_id != task.page_id:
        _require_editable_page(db_session, user, page_id)
    elif request.status == ScheduledTaskStatus.ACTIVE:
        _require_runnable_page(db_session, user, page_id)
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
    mentions = _mentions_in_prompt(
        request.prompt or task.prompt,
        task.mentions if request.mentions is None else request.mentions,
    )
    task = update_scheduled_task(
        db_session=db_session,
        task=task,
        name=request.name,
        prompt=request.prompt,
        mentions=mentions,
        rrule=rrule,
        timezone=timezone,
        editor_mode=editor_mode,
        status=request.status,
        integrations=request.integrations,
        page_id=request.page_id if changes_page else UNSET,
        now=now,
    )
    db_session.commit()
    if request.status == ScheduledTaskStatus.PAUSED:
        _cancel_parked_fires(db_session, user, task_id)
    db_session.refresh(task)
    return _detail(db_session, task)


def _cancel_parked_fires(db_session: Session, user: User, task_id: UUID) -> None:
    """Cancel the parked runs of fires of a paused task. A Pause that a
    retry repeats cancels again. The task lock makes a Resume wait, so a
    fire after the Resume is not cancelled. A run whose response runs, or
    that an approval resumed, goes on to its end (`cancel_parked_response`).
    A run whose status still says RUNNING is checked too: its response can
    park before its status follows."""
    task = get_scheduled_task(
        db_session=db_session, task_id=task_id, user_id=user.id, lock=True
    )
    if task.status == ScheduledTaskStatus.PAUSED:
        cancel_parked_runs__no_commit(
            db_session,
            get_current_tenant_id(),
            list_chat_runs_in_flight(
                db_session=db_session,
                task_id=task.id,
                trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
            ),
            ScheduledTaskErrorClass.USER_CANCELLED,
            TASK_PAUSED_FAILURE,
        )
    db_session.commit()


def remove_deleted_integration(
    db_session: Session, user: User, task_id: UUID, removed_id: int
) -> ScheduledTaskDetail:
    task = get_scheduled_task(db_session=db_session, task_id=task_id, user_id=user.id)
    delete_removed_integration__no_commit(db_session, task.id, removed_id)
    db_session.commit()
    return _detail(db_session, task)


def delete_task(db_session: Session, user: User, task_id: UUID) -> None:
    """Soft-delete a task and end its pending runs; the task keeps its runs.
    A task that is deleted already stays deleted. The Stop requests go
    before the commit: a delete that fails after them leaves the task, and
    the owner can delete it again."""
    soft_delete_scheduled_task(db_session=db_session, task_id=task_id, user_id=user.id)
    stop_runs_of_deleted_task__no_commit(db_session, get_current_tenant_id(), task_id)
    db_session.commit()


def run_task_now(db_session: Session, user: User, task_id: UUID) -> RunNowResponse:
    """Start a run now, also of a paused task. The next fire does not change.

    Raises OnyxError(CONFLICT) while a run is queued or running, and for a
    task that names a page, OnyxError(INVALID_INPUT) when the page is gone
    and OnyxError(FEATURE_DISABLED) while hosted pages are off.
    """
    # The task row lock serializes run-now calls, so only one run starts.
    task = get_scheduled_task(
        db_session=db_session, task_id=task_id, user_id=user.id, lock=True
    )
    _require_runnable_page(db_session, user, task.page_id)
    if has_in_flight_run_for_task(db_session=db_session, task_id=task.id):
        raise OnyxError(
            OnyxErrorCode.CONFLICT, "A run of this automation is already in progress"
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
    """The integrations of the task (of a new task when `task_id` is None)
    and the skills that its runs get. A lookup that fails gives None for its
    list."""
    integrations: list[ApprovalIntegration] | None = None
    skills: list[ApprovalSkill] | None = None
    try:
        views = (
            [view for view, _ in _new_task_integrations(db_session, user)]
            if task_id is None
            else [
                view
                for view in list_task_integration_views(db_session, user, task_id)
                if view.enabled and view.runnable and view.action_settings is not None
            ]
        )
        integrations = [
            ApprovalIntegration(
                id=view.id,
                name=view.name,
                needs_sign_in=view.status.state
                in (ConnectionState.NOT_CONNECTED, ConnectionState.NEEDS_RECONNECT),
            )
            for view in views
        ]
        skills = [
            ApprovalSkill(
                # A built-in's version is its id. A custom skill's is its plugin.
                id=skill.version_id if skill.plugin_id is None else skill.plugin_id,
                source="builtin" if skill.plugin_id is None else "custom",
                name=skill.name,
                description=clip_summary(skill.short_description or skill.description)
                or None,
            )
            for skill in skills_for_tools(
                list_chat_skills(
                    db_session, user, with_sandbox=sandbox_tools_available()
                ),
                (),
            )
        ]
    except Exception:
        logger.exception("scheduled_task_approval_lookup_failed")
    return integrations, skills


def _validation_message(error: ValidationError) -> str:
    """The first problem of `error`, without the prefix that pydantic adds to
    the message of a ValueError."""
    first = error.errors()[0]
    cause = first.get("ctx", {}).get("error")
    return str(cause) if isinstance(cause, ValueError) else first["msg"]


def preview_schedule(
    mode: EditorMode, payload: dict[str, Any], timezone: str, now: datetime
) -> SchedulePreview:
    """What a save of the editor schedule at `now` would store: its
    description and next fires, or the reason that a save refuses it."""
    try:
        rrule = validate_rrule(
            compile_to_rrule(
                EDITOR_PAYLOAD_MODELS[mode].model_validate(payload), timezone, now
            ),
            timezone,
            now,
        )
    except ValidationError as e:
        return _refused_preview(_validation_message(e))
    except ValueError as e:
        return _refused_preview(str(e))
    first = next_fires(rrule, timezone, now, 1)
    # The same search as `_detail`: the window of a sparse rule starts again
    # at its first fire, so the preview shows the runs that a save shows.
    return SchedulePreview(
        human_readable_schedule=describe_rrule(rrule, timezone),
        next_runs=[
            *first,
            *next_fires(rrule, timezone, first[0], NEXT_RUNS_PREVIEW_COUNT - 1),
        ]
        if first
        else [],
        error=None,
        min_interval_minutes=SCHEDULED_TASK_MIN_INTERVAL_MINUTES,
    )


def _refused_preview(error: str) -> SchedulePreview:
    return SchedulePreview(
        human_readable_schedule=None,
        next_runs=[],
        error=error,
        min_interval_minutes=SCHEDULED_TASK_MIN_INTERVAL_MINUTES,
    )


def _approval_schedule(rrule: str, timezone: str) -> dict[str, Any]:
    """The schedule fields of an approval card. `rrule` is valid."""
    return {
        "schedule": describe_rrule(rrule, timezone),
        "timezone": timezone,
        "rrule": rrule,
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
        **_approval_schedule(request.rrule, request.timezone),
        integrations=integrations,
        skills=skills,
    )


def resume_approval(
    user_id: UUID, task_id: UUID, request: TaskUpdate
) -> ScheduledTaskResumeApproval | None:
    """What the user approves for an agent's update that turns a paused task
    of the user on: the task with the values that the update gives it, its
    next fires, its integrations and the skills that its runs get, and the
    rule that the run saves. None when the update does not turn a paused task
    of the user on (it needs no approval or fails). A task whose schedule has
    ended keeps it: the card shows no next run, and the resume completes the
    task.

    Raises ValueError for a new schedule that is not valid, and raises for a
    failed database read."""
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
        new_rrule, new_timezone, _ = _updated_schedule(task, request, now)
        timezone = new_timezone or task.timezone
        rrule = (
            task.rrule
            if new_rrule is None and new_timezone is None
            else validate_rrule(new_rrule or task.rrule, timezone, now)
        )
        integrations, skills = _approval_lists(db_session, user, task.id)
        return ScheduledTaskResumeApproval(
            task_id=str(task.id),
            task_updated_at=task.updated_at,
            name=request.name or task.name,
            prompt=request.prompt or task.prompt,
            **_approval_schedule(rrule, timezone),
            integrations=integrations,
            skills=skills,
        )
