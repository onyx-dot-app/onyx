"""FastAPI router for scheduled tasks, mounted at ``/scheduled-tasks``.

A thin HTTP layer: the task operations are in
``onyx.scheduled_tasks.operations``, which the agent tools call too. The
router compiles the editor payload of a create request to a rule (an update
compiles its payload in ``operations.update_task``) and reads run history.
"""

from __future__ import annotations

import base64
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, model_validator
from sqlalchemy.orm import Session

from onyx.auth.permissions import require_permission
from onyx.chat.mention_models import PromptMentions
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import (
    Permission,
    ScheduledTaskRunStatus,
    ScheduledTaskStatus,
    ScheduledTaskTriggerSource,
)
from onyx.db.models import ScheduledTaskRun, User
from onyx.db.scheduled_task import (
    get_run_of_chat_session,
    get_scheduled_task,
    list_runs_for_task,
    mark_runs_viewed,
    unread_run_counts_for_user,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.craft import list_task_integration_views
from onyx.scheduled_tasks import operations
from onyx.scheduled_tasks.models import (
    EditedTaskPrompt,
    EditorSchedule,
    RequestedTaskStatus,
    RunNowResponse,
    RunSummary,
    ScheduledTaskDetail,
    ScheduledTaskListItem,
    SchedulePreview,
    TaskCreate,
    TaskName,
    TaskPrompt,
    TaskUpdate,
)
from onyx.scheduled_tasks.schedule import (
    EDITOR_PAYLOAD_MODELS,
    EditorMode,
    EditorPayload,
    TimezoneName,
    compile_to_rrule,
)
from onyx.server.features.scheduled_tasks.models import TaskIntegrationView
from onyx.tools.models import IntegrationLinkConfiguration
from onyx.utils.datetime import datetime_to_utc

RUNS_DEFAULT_PAGE_SIZE = 50
RUNS_MAX_PAGE_SIZE = 100

RUNS_VIEWED_MAX_ENTRIES = 1000


router = APIRouter(prefix="/scheduled-tasks")


class _Forbid(BaseModel):
    """Base model that rejects unknown fields."""

    model_config = ConfigDict(extra="forbid")


def _dispatch_editor_payload(data: Any) -> Any:
    """``model_validator(mode="before")`` helper.

    Routes a raw ``editor_payload`` dict to the typed payload model that
    pairs with ``editor_mode``. After this runs, ``editor_payload`` is a
    fully validated ``IntervalPayload`` / ``DailyWeeklyPayload`` /
    ``AdvancedPayload`` instance — never a raw dict. Mismatched shapes
    surface as Pydantic ``ValidationError`` → 422 at the FastAPI layer.
    """
    if not isinstance(data, dict):
        return data
    mode = data.get("editor_mode")
    raw = data.get("editor_payload")
    if not isinstance(raw, dict):
        # ``editor_mode`` validation (Literal) catches invalid modes; ``None``
        # / non-dict payloads fall through to the field-level required check.
        return data
    model_cls = EDITOR_PAYLOAD_MODELS.get(mode) if isinstance(mode, str) else None
    if model_cls is None:
        # Let the ``editor_mode`` Literal validator produce the canonical
        # error message; leave the raw payload in place.
        return data
    data["editor_payload"] = model_cls.model_validate(raw)
    return data


class ScheduledTaskCreate(_Forbid):
    """Request body for ``POST /scheduled-tasks``."""

    name: TaskName
    prompt: TaskPrompt
    editor_mode: EditorMode
    editor_payload: EditorPayload
    timezone: TimezoneName = "UTC"
    status: RequestedTaskStatus = ScheduledTaskStatus.ACTIVE
    run_immediately: bool = False
    integrations: list[IntegrationLinkConfiguration] | None = None
    # The hosted page that the task refreshes.
    page_id: UUID | None = None
    mentions: PromptMentions = Field(default_factory=list)

    _dispatch = model_validator(mode="before")(_dispatch_editor_payload)


class ScheduledTaskPatch(_Forbid):
    """Request body for ``PATCH /scheduled-tasks/{id}``.

    All fields are optional; ``editor_mode`` and ``editor_payload`` must be
    supplied together (enforced below). ``page_id`` changes the page only
    when the body has the field: an id names the page, and null removes it.
    """

    name: TaskName | None = None
    prompt: EditedTaskPrompt | None = None
    editor_mode: EditorMode | None = None
    editor_payload: EditorPayload | None = None
    timezone: TimezoneName | None = None
    status: RequestedTaskStatus | None = None
    integrations: list[IntegrationLinkConfiguration] | None = None
    page_id: UUID | None = None
    mentions: PromptMentions | None = None

    _dispatch = model_validator(mode="before")(_dispatch_editor_payload)

    @model_validator(mode="after")
    def _editor_pair_consistency(self) -> ScheduledTaskPatch:
        if (self.editor_mode is None) != (self.editor_payload is None):
            raise ValueError("editor_mode and editor_payload must be supplied together")
        return self


class SchedulePreviewRequest(_Forbid):
    """Request body for ``POST /scheduled-tasks/schedule-preview``. The
    payload stays raw: a payload that a save refuses is a preview result,
    not a request error."""

    editor_mode: EditorMode
    editor_payload: dict[str, Any]
    timezone: TimezoneName = "UTC"


class ScheduledRunContextResponse(BaseModel):
    """The run of a scheduled-run session, for the banner above its chat."""

    run_id: str
    task_id: str
    task_name: str
    status: ScheduledTaskRunStatus
    trigger_source: ScheduledTaskTriggerSource
    started_at: datetime
    finished_at: datetime | None
    revision: int
    viewed_revision: int | None

    @classmethod
    def from_run(cls, run: ScheduledTaskRun) -> ScheduledRunContextResponse:
        return cls(
            run_id=str(run.id),
            task_id=str(run.task_id),
            task_name=run.task.name,
            status=run.status,
            trigger_source=run.trigger_source,
            started_at=run.started_at,
            finished_at=run.finished_at,
            revision=run.version,
            viewed_revision=run.viewed_revision,
        )


class ScheduledTaskListResponse(BaseModel):
    items: list[ScheduledTaskListItem]


class RunListResponse(BaseModel):
    items: list[RunSummary]
    next_cursor: str | None


class UnviewedTaskCountResponse(BaseModel):
    count: int


class RunsViewedRequest(_Forbid):
    revisions: dict[UUID, PositiveInt] = Field(max_length=RUNS_VIEWED_MAX_ENTRIES)


def _encode_cursor(run: ScheduledTaskRun) -> str:
    raw = f"{run.started_at.isoformat()}|{run.id}"
    return base64.urlsafe_b64encode(raw.encode()).decode()


def _decode_cursor(cursor: str | None) -> tuple[datetime, UUID] | None:
    """``None`` and the empty string both mean "first page"."""
    if not cursor:
        return None
    try:
        started_at, run_id = (
            base64.urlsafe_b64decode(cursor.encode()).decode().split("|")
        )
        return datetime_to_utc(datetime.fromisoformat(started_at)), UUID(run_id)
    except ValueError as e:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, "Invalid cursor") from e


@router.get("")
def list_scheduled_tasks(
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> ScheduledTaskListResponse:
    """List the caller's scheduled tasks, newest first."""
    return ScheduledTaskListResponse(items=operations.list_tasks(db_session, user))


@router.get("/unviewed-count")
def get_unviewed_task_count(
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> UnviewedTaskCountResponse:
    """Number of the caller's tasks with run results they have not opened."""
    unviewed = unread_run_counts_for_user(db_session=db_session, user_id=user.id)
    return UnviewedTaskCountResponse(count=len(unviewed))


# Declared before ``/{task_id}`` so the literal path wins.
@router.get("/action-policies")
def list_new_task_action_policies(
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> list[TaskIntegrationView]:
    """The catalog a new task starts from."""
    return list_task_integration_views(db_session, user, None)


@router.post("/schedule-preview")
def preview_schedule(
    request: SchedulePreviewRequest,
    _: User = Depends(require_permission(Permission.BASIC_ACCESS)),
) -> SchedulePreview:
    """The description and next fires of an editor schedule before a save,
    or the reason that a save would refuse it."""
    return operations.preview_schedule(
        request.editor_mode,
        request.editor_payload,
        request.timezone,
        datetime.now(tz=UTC),
    )


@router.get("/chat-sessions/{chat_session_id}/run")
def get_chat_session_run(
    chat_session_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> ScheduledRunContextResponse | None:
    """The run of a chat, for its banner. None: the chat is not a run. The
    chat view asks on every open, so a normal chat is not an error."""
    run = get_run_of_chat_session(db_session, chat_session_id, user.id)
    return ScheduledRunContextResponse.from_run(run) if run is not None else None


@router.post("")
def create_task(
    request: ScheduledTaskCreate,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> ScheduledTaskDetail:
    """Create a task. The editor payload compiles to a rule in the request's
    time zone. A request with no integrations turns on each integration of
    the new-task catalog. ``run_immediately`` also starts a run."""
    return operations.create_task(
        db_session,
        user,
        TaskCreate(
            name=request.name,
            prompt=request.prompt,
            rrule=compile_to_rrule(
                request.editor_payload, request.timezone, datetime.now(tz=UTC)
            ),
            timezone=request.timezone,
            editor_mode=request.editor_mode,
            status=request.status,
            run_immediately=request.run_immediately,
            integrations=request.integrations,
            page_id=request.page_id,
            mentions=request.mentions,
        ),
    )


@router.get("/{task_id}")
def get_task(
    task_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> ScheduledTaskDetail:
    """Fetch one task + the next 3 fire times for the UI preview."""
    return operations.get_task(db_session, user, task_id)


@router.patch("/{task_id}")
def patch_task(
    task_id: UUID,
    request: ScheduledTaskPatch,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> ScheduledTaskDetail:
    """Apply a partial update. An editor payload compiles to a rule in the
    request's time zone, else in the task's (operations.update_task)."""
    update = TaskUpdate(
        name=request.name,
        prompt=request.prompt,
        schedule=None
        if request.editor_mode is None or request.editor_payload is None
        else EditorSchedule(mode=request.editor_mode, payload=request.editor_payload),
        timezone=request.timezone,
        status=request.status,
        integrations=request.integrations,
        mentions=request.mentions,
    )
    if "page_id" in request.model_fields_set:
        update.page_id = request.page_id
    return operations.update_task(db_session, user, task_id, update)


@router.delete("/{task_id}/removed-integrations/{removed_id}")
def remove_deleted_integration(
    task_id: UUID,
    removed_id: int,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> ScheduledTaskDetail:
    """Remove the record of an integration that an admin deleted."""
    return operations.remove_deleted_integration(db_session, user, task_id, removed_id)


@router.delete("/{task_id}")
def delete_task(
    task_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> Response:
    """Soft-delete a task. Deleting an already-deleted task is a no-op; a
    task that is missing or owned by another user is a 404."""
    operations.delete_task(db_session, user, task_id)
    return Response(status_code=204)


@router.post("/{task_id}/run-now")
def run_now(
    task_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> RunNowResponse:
    """Fire a one-off ``manual_run_now`` execution. Allowed on PAUSED tasks.
    A 409 while a run is QUEUED or RUNNING. For a task that names a page, a
    400 when the page is gone and a 403 while hosted pages are off."""
    return operations.run_task_now(db_session, user, task_id)


@router.get("/{task_id}/runs")
def list_task_runs(
    task_id: UUID,
    cursor: str | None = Query(default=None),
    limit: int = Query(default=RUNS_DEFAULT_PAGE_SIZE, ge=1, le=RUNS_MAX_PAGE_SIZE),
    unviewed: bool = Query(default=False),
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> RunListResponse:
    """Paginated run history for a task, newest first.

    ``cursor`` is the opaque ``next_cursor`` of the previous page. ``next_cursor`` is ``None`` when the last page is
    reached. ``unviewed`` keeps only runs with results the owner has not
    opened.

    Raises ``OnyxError(NOT_FOUND)`` when the task is missing, soft-deleted,
    or owned by another user (ownership check happens inside the DB op).
    """
    runs = list_runs_for_task(
        db_session=db_session,
        task_id=task_id,
        user_id=user.id,
        cursor=_decode_cursor(cursor),
        limit=limit,
        unviewed_only=unviewed,
    )
    # A full page may be the last one; the client stops at an empty page.
    return RunListResponse(
        items=[RunSummary.from_model(run) for run in runs],
        next_cursor=_encode_cursor(runs[-1]) if len(runs) == limit else None,
    )


@router.patch("/{task_id}/runs/viewed")
def view_task_runs(
    task_id: UUID,
    body: RunsViewedRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> RunListResponse:
    try:
        runs = mark_runs_viewed(
            db_session=db_session,
            task_id=task_id,
            user_id=user.id,
            revisions=body.revisions,
        )
    except ValueError as error:
        raise OnyxError(OnyxErrorCode.CONFLICT, str(error)) from error
    response = RunListResponse(
        items=[RunSummary.from_model(run) for run in runs], next_cursor=None
    )
    db_session.commit()
    return response


@router.get("/{task_id}/action-policies")
def list_task_action_policies(
    task_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> list[TaskIntegrationView]:
    """The integrations the task can use, each marked when the task uses it, with
    the setting and the effective policy of each action."""
    get_scheduled_task(db_session=db_session, task_id=task_id, user_id=user.id)
    return list_task_integration_views(db_session, user, task_id)
