import uuid
from collections.abc import Generator
from datetime import datetime
from typing import IO, Optional

from fastapi_users_db_sqlalchemy import UUID_ID
from sqlalchemy import cast, select
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Session, aliased

from ee.onyx.db.license import acquire_advisory_xact_lock, advisory_lock_id
from ee.onyx.server.reporting.usage_export_models import (
    USAGE_REPORT_MEDIA_TYPE,
    ChatMessageSkeleton,
    FlowType,
    UsageReportJob,
    UsageReportJobRequest,
    UsageReportMetadata,
    UsageReportRequest,
)
from onyx.configs.constants import FileOrigin, MessageType, OnyxCeleryTask
from onyx.db.models import ChatMessage, ChatSession, Persona, UsageReport, User
from onyx.db.tasks import (
    delete_open_task,
    get_all_tasks_with_prefix,
    get_task_with_id,
    register_task,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.file_store import get_default_file_store
from shared_configs.contextvars import get_current_tenant_id


def get_empty_chat_messages_entries__paginated(
    db_session: Session,
    period: tuple[datetime, datetime],
    limit: int | None = 500,
    initial_time: datetime | None = None,
) -> tuple[Optional[datetime], list[ChatMessageSkeleton]]:
    """Returns a tuple where:
    first element is the most recent timestamp out of the sessions iterated
    - this timestamp can be used to paginate forward in time
    - None when no session is left
    second element is a list of messages belonging to all the sessions iterated

    Only messages of type USER are returned
    """
    page = (
        select(ChatSession.id)
        .where(ChatSession.time_created.between(period[0], period[1]))
        .order_by(ChatSession.time_created)
        .limit(limit)
    )
    if initial_time:
        page = page.where(ChatSession.time_created > initial_time)

    question = aliased(ChatMessage)
    answer = aliased(ChatMessage)
    # An outer join keeps a chat without a question, whose time still moves the
    # page forward. Each answer to a question is one row, so every model that
    # ran is in the report. A question without an answer is one row too.
    rows = db_session.execute(
        select(
            ChatSession.id.label("chat_session_id"),
            ChatSession.time_created,
            ChatSession.user_id,
            ChatSession.onyxbot_flow,
            User.email.label("user_email"),  # ty: ignore[unresolved-attribute]
            Persona.name.label("assistant_name"),
            question.id.label("message_id"),
            question.time_sent,
            question.token_count,
            answer.model_display_name.label("llm_model"),
        )
        .outerjoin(User, ChatSession.user_id == User.id)
        .outerjoin(Persona, ChatSession.persona_id == Persona.id)
        .outerjoin(
            question,
            (question.chat_session_id == ChatSession.id)
            & (question.message_type == MessageType.USER),
        )
        .outerjoin(
            answer,
            (answer.parent_message_id == question.id)
            & (answer.message_type == MessageType.ASSISTANT),
        )
        .where(ChatSession.id.in_(page))
        .order_by(ChatSession.time_created, ChatSession.id, question.id, answer.id)
    ).all()
    if not rows:
        return None, []

    return rows[-1].time_created, [
        ChatMessageSkeleton(
            message_id=row.message_id,
            chat_session_id=row.chat_session_id,
            user_id=str(row.user_id) if row.user_id else None,
            flow_type=FlowType.SLACK if row.onyxbot_flow else FlowType.CHAT,
            time_sent=row.time_sent,
            assistant_name=row.assistant_name,
            user_email=row.user_email,
            number_of_tokens=row.token_count,
            llm_model=row.llm_model,
        )
        for row in rows
        if row.message_id is not None
    ]


def get_all_empty_chat_message_entries(
    db_session: Session,
    period: tuple[datetime, datetime],
) -> Generator[list[ChatMessageSkeleton], None, None]:
    """period is the range of time over which to fetch messages."""
    initial_time: Optional[datetime] = period[0]
    while True:
        time_created, message_skeletons = get_empty_chat_messages_entries__paginated(
            db_session,
            period,
            initial_time=initial_time,
        )

        if time_created is None:
            return

        yield message_skeletons

        initial_time = time_created


def usage_report_id_in_use(db_session: Session, report_id: uuid.UUID) -> bool:
    """Checks whether a usage report already exists for the given report_id.

    report_name is formatted as `{date}_{report_id}_usage_report.zip`, so a
    substring match on report_id is sufficient to detect reuse.
    """
    return (
        db_session.query(UsageReport)
        .filter(UsageReport.report_name.contains(str(report_id)))
        .first()
        is not None
    )


def get_all_usage_reports(db_session: Session) -> list[UsageReportMetadata]:
    usage_reports = db_session.query(UsageReport).all()
    user_ids = {r.requestor_user_id for r in usage_reports if r.requestor_user_id}
    user_emails = {
        user.id: user.email
        for user in db_session.query(User)
        .filter(cast(User.id, UUID).in_(user_ids))
        .all()
    }

    return [
        UsageReportMetadata(
            report_name=r.report_name,
            display_name=r.display_name,
            requestor=(
                user_emails.get(r.requestor_user_id) if r.requestor_user_id else None
            ),
            time_created=r.time_created,
            period_from=r.period_from,
            period_to=r.period_to,
        )
        for r in usage_reports
    ]


def get_usage_report_data(
    report_display_name: str,
) -> IO:
    """
    Get the usage report data from the file store.

    Args:
        db_session: The database session.
        report_display_name: The display name of the usage report. Also assumes
                             that the file is stored with this as the ID in the file store.

    Returns:
        The usage report data.
    """
    file_store = get_default_file_store()
    if not file_store.has_file(
        file_id=report_display_name,
        file_origin=FileOrigin.GENERATED_REPORT,
        file_type=USAGE_REPORT_MEDIA_TYPE,
    ):
        raise ValueError(f"Usage report {report_display_name} not found")

    # usage report may be very large, so don't load it all into memory
    return file_store.read_file(
        file_id=report_display_name, mode="b", use_tempfile=True
    )


def write_usage_report(
    db_session: Session,
    report_name: str,
    user_id: uuid.UUID | UUID_ID | None,
    period: tuple[datetime, datetime] | None,
) -> UsageReport:
    new_report = UsageReport(
        report_name=report_name,
        requestor_user_id=user_id,
        period_from=period[0] if period else None,
        period_to=period[1] if period else None,
    )
    db_session.add(new_report)
    db_session.commit()
    return new_report


def _get_usage_report(db_session: Session, report_name: str) -> UsageReport:
    report = (
        db_session.query(UsageReport)
        .filter(UsageReport.report_name == report_name)
        .first()
    )
    if report is None:
        raise OnyxError(
            OnyxErrorCode.NOT_FOUND, f"Usage report {report_name} not found"
        )
    return report


def usage_report_download_name(db_session: Session, report_name: str) -> str:
    """The file name of a downloaded report: the name that an admin gave it,
    as a ZIP, or else the name of the stored file."""
    display_name = db_session.scalar(
        select(UsageReport.display_name).where(UsageReport.report_name == report_name)
    )
    if not display_name:
        return report_name
    if display_name.lower().endswith(".zip"):
        return display_name
    return f"{display_name}.zip"


def rename_usage_report(
    db_session: Session, report_name: str, display_name: str | None
) -> None:
    _get_usage_report(db_session, report_name).display_name = display_name
    db_session.commit()


def delete_usage_report(db_session: Session, report_name: str) -> None:
    """Deletes the report row and its ZIP in one transaction, so a failed
    file delete keeps the row and the admin can try again. The row points at
    the file record, so it goes first."""
    db_session.delete(_get_usage_report(db_session, report_name))
    db_session.flush()
    get_default_file_store().delete_file(
        report_name, error_on_missing=False, db_session=db_session
    )
    # The file store commits only when it finds the file record.
    db_session.commit()


def cancel_usage_report_job(db_session: Session, report_id: uuid.UUID) -> bool:
    """Cancels a report that waits or builds. The worker starts and publishes
    a requested report only while its job row exists, so the delete of the
    row is the cancel. False when no such job is open."""
    return delete_open_task(
        db_session, f"{OnyxCeleryTask.GENERATE_USAGE_REPORT_TASK}_{report_id}"
    )


def get_usage_report_jobs(db_session: Session) -> list[UsageReportJob]:
    tasks = get_all_tasks_with_prefix(
        db_session, OnyxCeleryTask.GENERATE_USAGE_REPORT_TASK
    )
    requests = {
        task.task_id: UsageReportRequest.model_validate(task.details)
        for task in tasks
        if task.details is not None
    }
    user_ids = {
        request.requestor_user_id
        for request in requests.values()
        if request.requestor_user_id is not None
    }
    emails: dict[uuid.UUID, str] = {}
    if user_ids:
        emails = dict(
            db_session.execute(
                select(User.id, User.email).where(  # ty: ignore[no-matching-overload]
                    User.id.in_(user_ids)  # ty: ignore[unresolved-attribute]
                )
            )
            .tuples()
            .all()
        )
    jobs: list[UsageReportJob] = []
    for task in tasks:
        request = requests.get(task.task_id)
        jobs.append(
            UsageReportJob(
                report_id=uuid.UUID(task.task_id),
                status=task.status,
                time_created=task.register_time,
                request=(
                    UsageReportJobRequest(
                        requestor=(
                            emails.get(request.requestor_user_id)
                            if request.requestor_user_id
                            else None
                        ),
                        period_from=request.period_from,
                        period_to=request.period_to,
                    )
                    if request
                    else None
                ),
            )
        )
    return jobs


def register_usage_report_job(
    db_session: Session, report_id: uuid.UUID, request: UsageReportRequest
) -> None:
    acquire_advisory_xact_lock(
        db_session,
        advisory_lock_id("usage_report", f"{get_current_tenant_id()}:{report_id}"),
    )
    if (
        usage_report_id_in_use(db_session, report_id)
        or get_task_with_id(db_session, str(report_id)) is not None
    ):
        raise OnyxError(
            OnyxErrorCode.DUPLICATE_RESOURCE, f"report_id {report_id} is already in use"
        )
    register_task(
        task_name=f"{OnyxCeleryTask.GENERATE_USAGE_REPORT_TASK}_{report_id}",
        db_session=db_session,
        task_id=str(report_id),
        details=request.model_dump(mode="json"),
    )
