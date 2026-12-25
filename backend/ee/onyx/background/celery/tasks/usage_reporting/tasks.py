from datetime import datetime
from uuid import UUID

from celery import Task, shared_task
from sqlalchemy.orm import Session

from ee.onyx.server.reporting.usage_export_models import UsageReportNotificationData
from onyx.configs.app_configs import JOB_TIMEOUT
from onyx.configs.constants import NotificationType, OnyxCeleryTask
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import NotificationSeverity, TaskStatus
from onyx.db.notification import create_notification
from onyx.db.tasks import claim_task_with_id, fail_task_with_id, get_task_with_id
from onyx.utils.logger import setup_logger

logger = setup_logger()

# The Reports tab of the Usage & Analytics page.
_REPORTS_LINK = "/admin/usage-and-analytics?tab=reports"


def _notify_requestor(
    db_session: Session,
    user_id: UUID | None,
    report_id: str | None,
    display_name: str | None,
    failed: bool,
) -> None:
    """Tells the admin who asked for the report that it is ready or that it
    failed. A scheduled report has no requestor and notifies nobody. A
    notification that cannot be written must not change the job's result."""
    if user_id is None or report_id is None:
        return
    subject = f'Usage report "{display_name}"' if display_name else "Your usage report"
    try:
        create_notification(
            user_id=user_id,
            notif_type=(
                NotificationType.USAGE_REPORT_FAILED
                if failed
                else NotificationType.USAGE_REPORT_READY
            ),
            db_session=db_session,
            title=f"{subject} failed" if failed else f"{subject} is ready",
            description=(
                "Generate the report again."
                if failed
                else "Download it from the Reports tab."
            ),
            additional_data=UsageReportNotificationData(
                report_id=report_id, link=_REPORTS_LINK
            ).model_dump(mode="json"),
            severity=(
                NotificationSeverity.WARNING if failed else NotificationSeverity.INFO
            ),
        )
    except Exception:
        db_session.rollback()
        logger.exception("Failed to notify the requestor of usage report %s", report_id)


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.GENERATE_USAGE_REPORT_TASK,
    ignore_result=True,
    soft_time_limit=JOB_TIMEOUT,
    bind=True,
    trail=False,
)
def generate_usage_report_task(
    self: Task,
    *,
    tenant_id: str,  # noqa: ARG001
    user_id: str | None = None,
    period_from: str | None = None,
    period_to: str | None = None,
    report_id: str | None = None,
    display_name: str | None = None,
) -> None:
    """User-initiated usage report generation task"""
    from ee.onyx.server.reporting.usage_export_generation import create_new_usage_report

    task_id = self.request.id
    requestor_id = UUID(user_id) if user_id else None
    with get_session_with_current_tenant() as db_session:
        # A manual request saves a job row under its task id first. A scheduled
        # run, or a task sent before job rows existed, has none.
        tracked = (
            task_id is not None and get_task_with_id(db_session, task_id) is not None
        )
        if tracked and not claim_task_with_id(db_session, task_id):
            return
        try:
            period = None
            if period_from and period_to:
                period = (
                    datetime.fromisoformat(period_from),
                    datetime.fromisoformat(period_to),
                )
            create_new_usage_report(
                db_session=db_session,
                user_id=requestor_id,
                period=period,
                report_id=report_id,
                task_id=task_id if tracked else None,
                display_name=display_name,
            )
        except Exception:
            if tracked:
                fail_task_with_id(db_session, task_id, TaskStatus.STARTED)
            else:
                db_session.rollback()
            _notify_requestor(
                db_session, requestor_id, report_id, display_name, failed=True
            )
            raise
        _notify_requestor(
            db_session, requestor_id, report_id, display_name, failed=False
        )
