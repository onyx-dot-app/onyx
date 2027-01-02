from collections.abc import Generator
from datetime import datetime, timezone
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from ee.onyx.db.usage_export import (
    UsageReportMetadata,
    cancel_usage_report_job,
    delete_usage_report,
    get_all_usage_reports,
    get_usage_report_data,
    get_usage_report_jobs,
    register_usage_report_job,
    rename_usage_report,
    usage_report_download_name,
)
from ee.onyx.server.reporting.usage_export_models import (
    USAGE_REPORT_MEDIA_TYPE,
    USAGE_REPORT_NAME_MAX_LENGTH,
    UsageReportJob,
    UsageReportRequest,
)
from onyx.auth.permissions import require_permission
from onyx.background.celery.versioned_apps.client import app as client_app
from onyx.configs.constants import (
    USER_EXPORT_TASK_EXPIRES,
    OnyxCeleryQueues,
    OnyxCeleryTask,
)
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import Permission, TaskStatus
from onyx.db.models import User
from onyx.db.tasks import fail_task_with_id
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.constants import STANDARD_CHUNK_SIZE
from onyx.file_store.serving import build_content_disposition
from onyx.utils.audit import (
    AuditAction,
    AuditOutcome,
    actor_from_user,
    emit_audit_event,
)
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

router = APIRouter()


@router.get("/admin/usage-report-jobs")
def fetch_usage_report_jobs(
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> list[UsageReportJob]:
    return get_usage_report_jobs(db_session)


@router.delete("/admin/usage-report-jobs/{report_id}", status_code=204)
def cancel_report(
    report_id: UUID,
    user: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    """Cancels a report that waits or builds."""
    if not cancel_usage_report_job(db_session, report_id):
        raise OnyxError(
            OnyxErrorCode.NOT_FOUND, f"No usage report {report_id} is in progress"
        )
    emit_audit_event(
        AuditAction.USAGE_REPORT_CANCEL,
        AuditOutcome.SUCCESS,
        actor=actor_from_user(user),
        resource_type="usage_report",
        resource_id=str(report_id),
    )


class UsageReportName(BaseModel):
    """The name that an admin gives a report. Blank means no name."""

    display_name: str | None = Field(
        default=None, max_length=USAGE_REPORT_NAME_MAX_LENGTH
    )

    @field_validator("display_name")
    @classmethod
    def _blank_is_none(cls, value: str | None) -> str | None:
        return (value.strip() or None) if value else None


def _as_utc(value: datetime) -> datetime:
    """The stored bound is JSON, which keeps no offset seconds, and a bound
    with no offset reads differently in each time zone. UTC has neither
    problem. A bound with no offset is taken as UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class GenerateUsageReportParams(BaseModel):
    period_from: str | None = None
    period_to: str | None = None
    report_id: UUID | None = None


@router.post("/admin/usage-report", status_code=204)
def generate_report(
    params: GenerateUsageReportParams,
    user: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    period_from: datetime | None = None
    period_to: datetime | None = None
    if params.period_from and params.period_to:
        try:
            period_from = _as_utc(datetime.fromisoformat(params.period_from))
            period_to = _as_utc(datetime.fromisoformat(params.period_to))
        except ValueError as e:
            raise OnyxError(OnyxErrorCode.BAD_REQUEST, str(e))

    report_id = params.report_id or uuid4()
    register_usage_report_job(
        db_session,
        report_id,
        UsageReportRequest(
            requestor_user_id=user.id if user else None,
            period_from=period_from,
            period_to=period_to,
        ),
    )
    tenant_id = get_current_tenant_id()
    try:
        client_app.send_task(
            OnyxCeleryTask.GENERATE_USAGE_REPORT_TASK,
            expires=USER_EXPORT_TASK_EXPIRES,
            queue=OnyxCeleryQueues.PRIMARY,
            task_id=str(report_id),
            kwargs={
                "tenant_id": tenant_id,
                "user_id": str(user.id) if user else None,
                # The same bounds that the job stores, so that the report
                # and its pending row have one period.
                "period_from": period_from.isoformat() if period_from else None,
                "period_to": period_to.isoformat() if period_to else None,
                "report_id": str(report_id),
            },
        )
    except Exception:
        logger.exception("Failed to send usage report task report_id=%s", report_id)
        fail_task_with_id(db_session, str(report_id), TaskStatus.PENDING)
        raise OnyxError(
            OnyxErrorCode.SERVICE_UNAVAILABLE,
            "Failed to start the usage report.",
        )

    return None


@router.get("/admin/usage-report/{report_name}")
def read_usage_report(
    report_name: str,
    user: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> Response:
    try:
        file = get_usage_report_data(report_name)
    except (ValueError, RuntimeError) as e:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, str(e))
    download_name = usage_report_download_name(db_session, report_name)
    emit_audit_event(
        AuditAction.EXPORT_USAGE_REPORT,
        AuditOutcome.SUCCESS,
        actor=actor_from_user(user),
        resource_type="usage_report",
        resource_id=report_name,
    )

    def iterfile() -> Generator[bytes, None, None]:
        while True:
            chunk = file.read(STANDARD_CHUNK_SIZE)
            if not chunk:
                break
            yield chunk

    return StreamingResponse(
        content=iterfile(),
        media_type=USAGE_REPORT_MEDIA_TYPE,
        headers={
            "Content-Disposition": build_content_disposition(
                "attachment", download_name
            )
        },
    )


@router.patch("/admin/usage-report/{report_name}", status_code=204)
def rename_report(
    report_name: str,
    params: UsageReportName,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    rename_usage_report(db_session, report_name, params.display_name)


@router.delete("/admin/usage-report/{report_name}", status_code=204)
def delete_report(
    report_name: str,
    user: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    delete_usage_report(db_session, report_name)
    emit_audit_event(
        AuditAction.USAGE_REPORT_DELETE,
        AuditOutcome.SUCCESS,
        actor=actor_from_user(user),
        resource_type="usage_report",
        resource_id=report_name,
    )


@router.get("/admin/usage-report")
def fetch_usage_reports(
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> list[UsageReportMetadata]:
    try:
        return get_all_usage_reports(db_session)
    except ValueError as e:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, str(e))
