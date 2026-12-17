"""Admin routes for the scheduled tasks of every owner, mounted at
``/admin/scheduled-tasks``. An admin lists the tasks, pauses a task, and
transfers a task to another owner. Only the owner edits, runs or resumes a
task (``api.py``)."""

from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from onyx.auth.permissions import require_permission
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import Permission
from onyx.db.models import User
from onyx.scheduled_tasks import operations
from onyx.scheduled_tasks.models import (
    AdminScheduledTaskItem,
    AdminScheduledTaskTransfer,
)

router = APIRouter(prefix="/admin/scheduled-tasks")


class AdminScheduledTaskListResponse(BaseModel):
    items: list[AdminScheduledTaskItem]


class TransferScheduledTaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    new_owner_user_id: UUID


@router.get("")
def list_all_scheduled_tasks(
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> AdminScheduledTaskListResponse:
    """The tasks of every owner, newest first."""
    return AdminScheduledTaskListResponse(
        items=operations.list_tasks_of_all_owners(db_session)
    )


@router.post("/{task_id}/pause")
def pause_scheduled_task(
    task_id: UUID,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> AdminScheduledTaskItem:
    """Pause a task. A paused task stays paused; a completed task is a 400."""
    return operations.pause_task_as_admin(db_session, task_id)


@router.post("/{task_id}/transfer")
def transfer_scheduled_task(
    task_id: UUID,
    request: TransferScheduledTaskRequest,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> AdminScheduledTaskTransfer:
    """Make another active user, who can chat, the owner of a task."""
    return operations.transfer_task(db_session, task_id, request.new_owner_user_id)
