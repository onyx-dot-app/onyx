import csv
import io
import tempfile
from datetime import datetime

from celery import Task, shared_task

from ee.onyx.server.query_history.models import QuestionAnswerPairSnapshot
from onyx.background.task_utils import construct_query_history_report_name
from onyx.configs.app_configs import JOB_TIMEOUT
from onyx.configs.constants import (
    FileOrigin,
    FileType,
    OnyxCeleryTask,
    QueryHistoryType,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import TaskStatus
from onyx.db.tasks import (
    claim_task_with_id,
    delete_task_with_id,
    fail_task_with_id,
    get_started_task_for_update,
    is_task_started,
)
from onyx.file_store.file_store import get_default_file_store
from onyx.server.settings.store import load_settings
from onyx.utils.csv_utils import sanitize_csv_row
from onyx.utils.logger import setup_logger

logger = setup_logger()


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.EXPORT_QUERY_HISTORY_TASK,
    ignore_result=True,
    soft_time_limit=JOB_TIMEOUT,
    bind=True,
    trail=False,
)
def export_query_history_task(
    self: Task,
    *,
    start: datetime,
    end: datetime,
    start_time: datetime,
    # Need to include the tenant_id since the TenantAwareTask needs this
    tenant_id: str,  # noqa: ARG001
) -> None:
    from ee.onyx.server.query_history.api import (
        ONYX_ANONYMIZED_EMAIL,
        fetch_and_process_chat_session_history,
    )

    if not self.request.id:
        raise RuntimeError("No task id defined for this task; cannot identify it")

    task_id = self.request.id
    # A year of chats is too large to hold in memory.
    with tempfile.TemporaryFile() as report_file:
        report_text = io.TextIOWrapper(report_file, encoding="utf-8", newline="")
        writer = csv.DictWriter(
            report_text,
            fieldnames=list(QuestionAnswerPairSnapshot.model_fields.keys()),
        )
        writer.writeheader()

        with get_session_with_current_tenant() as db_session:
            if not claim_task_with_id(db_session, task_id):
                return
            try:
                snapshot_generator = fetch_and_process_chat_session_history(
                    db_session=db_session,
                    start=start,
                    end=end,
                )

                query_history_type = load_settings().query_history_type
                for snapshot in snapshot_generator:
                    if query_history_type == QueryHistoryType.ANONYMIZED:
                        snapshot.user_email = ONYX_ANONYMIZED_EMAIL

                    writer.writerows(
                        # Sanitize to prevent CSV/formula injection against
                        # whoever opens the export in a spreadsheet (ON-008).
                        sanitize_csv_row(qa_pair.to_json())
                        for qa_pair in QuestionAnswerPairSnapshot.from_chat_session_snapshot(
                            snapshot
                        )
                    )

            except Exception:
                logger.exception(
                    "Failed to export query history with task_id=%r", task_id
                )
                fail_task_with_id(db_session, task_id, TaskStatus.STARTED)
                raise

        report_name = construct_query_history_report_name(task_id)
        file_store = get_default_file_store()
        with get_session_with_current_tenant() as db_session:
            # Cleanup can fail the job while history is read. Do not upload then.
            if not is_task_started(db_session, task_id):
                return
            # End the transaction, so the upload holds no lock or open transaction.
            db_session.commit()
            try:
                report_text.flush()
                report_file.seek(0)
                file_store.save_file(
                    content=report_file,
                    display_name=report_name,
                    file_origin=FileOrigin.QUERY_HISTORY_CSV,
                    file_type=FileType.CSV,
                    file_metadata={
                        "start": start.isoformat(),
                        "end": end.isoformat(),
                        "start_time": start_time.isoformat(),
                    },
                    file_id=report_name,
                )
                # Serialize publication with the reaper. A failed job cannot publish.
                if get_started_task_for_update(db_session, task_id) is None:
                    db_session.rollback()
                    file_store.delete_file(report_name, error_on_missing=False)
                    return
                delete_task_with_id(
                    db_session=db_session,
                    task_id=task_id,
                )
            except Exception:
                logger.exception(
                    "Failed to save query history export file; report_name=%r",
                    report_name,
                )
                fail_task_with_id(db_session, task_id, TaskStatus.STARTED)
                raise
