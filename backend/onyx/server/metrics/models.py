from uuid import UUID

from pydantic import BaseModel, ConfigDict

from onyx.db.enums import ScheduledTaskRunStatus, ScheduledTaskTriggerSource


class RunEnd(BaseModel):
    """The end of an automation run, kept until its transaction commits."""

    model_config = ConfigDict(frozen=True)

    run_id: UUID
    task_id: UUID
    tenant_id: str
    status: ScheduledTaskRunStatus
    error_class: str
    trigger_source: ScheduledTaskTriggerSource
    duration_seconds: float | None
