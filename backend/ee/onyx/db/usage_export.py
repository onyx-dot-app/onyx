import uuid
from collections.abc import Generator
from datetime import datetime
from typing import IO, Optional

from fastapi_users_db_sqlalchemy import UUID_ID
from sqlalchemy import cast, select
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Session

from ee.onyx.db.license import acquire_advisory_xact_lock, advisory_lock_id
from ee.onyx.db.query_history import fetch_chat_sessions_eagerly_by_time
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
from onyx.db.models import ChatMessage, UsageReport, User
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
    second element is a list of messages belonging to all the sessions iterated

    Only messages of type USER are returned
    """
    chat_sessions = fetch_chat_sessions_eagerly_by_time(
        start=period[0],
        end=period[1],
        db_session=db_session,
        limit=limit,
        initial_time=initial_time,
    )

    message_skeletons: list[ChatMessageSkeleton] = []
    for chat_session in chat_sessions:
        flow_type = FlowType.SLACK if chat_session.onyxbot_flow else FlowType.CHAT

        # Group assistant messages by their parent (user) message id. A user
        # message can have multiple assistant children in multi-model branches
        # (e.g. "compare models") — we emit one row per branch so every model
        # invocation is represented in the report.
        assistant_children_by_parent: dict[int, list[ChatMessage]] = {}
        for message in chat_session.messages:
            if (
                message.message_type == MessageType.ASSISTANT
                and message.parent_message_id is not None
            ):
                assistant_children_by_parent.setdefault(
                    message.parent_message_id, []
                ).append(message)

        for message in chat_session.messages:
            # Only count user messages
            if message.message_type != MessageType.USER:
                continue

            user_email = chat_session.user.email if chat_session.user else None

            assistant_name = None
            if chat_session.persona:
                assistant_name = chat_session.persona.name

            children = sorted(
                assistant_children_by_parent.get(message.id, []),
                key=lambda c: c.id,
            )
            # Emit one row per assistant child so multi-model branches each
            # contribute their own model. If there is no assistant reply
            # (orphan / errored / still streaming), still emit a row with
            # llm_model=None so the user prompt is not dropped.
            paired_assistants: list[ChatMessage | None] = (
                list(children) if children else [None]
            )

            for paired_assistant in paired_assistants:
                llm_model = (
                    paired_assistant.model_display_name if paired_assistant else None
                )
                message_skeletons.append(
                    ChatMessageSkeleton(
                        message_id=message.id,
                        chat_session_id=chat_session.id,
                        user_id=(
                            str(chat_session.user_id) if chat_session.user_id else None
                        ),
                        flow_type=flow_type,
                        time_sent=message.time_sent,
                        assistant_name=assistant_name,
                        user_email=user_email,
                        number_of_tokens=message.token_count,
                        llm_model=llm_model,
                    )
                )
    if len(chat_sessions) == 0:
        return None, []

    return chat_sessions[-1].time_created, message_skeletons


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

        if not message_skeletons:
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
