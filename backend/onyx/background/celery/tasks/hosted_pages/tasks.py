from datetime import datetime, timezone
from uuid import UUID

from celery import shared_task
from sqlalchemy.orm import Session

from onyx.background.celery.apps.app_base import task_logger
from onyx.configs.constants import NotificationType, OnyxCeleryTask
from onyx.db.chat import delete_chat_artifact, get_chat_artifact_file
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.hosted_page import (
    HOSTED_PAGE_EXPIRY_WARNING,
    claim_unused_hosted_pages__no_commit,
    get_hosted_pages_to_warn,
    mark_hosted_page_warned__no_commit,
)
from onyx.db.notification import create_notification
from onyx.indexing.chat_artifact_index import delete_chat_artifacts_from_index
from onyx.server.settings.store import load_hosted_page_retention

# One run handles this many warnings and this many deletions.
_BATCH_SIZE = 100


def _warn_owner__no_commit(
    db_session: Session, artifact_id: UUID, now: datetime
) -> None:
    """Tells the page's owner that the page will be deleted, and starts the
    week that the owner has to open it. A page whose chat is deleted has no
    one to tell, so only the week starts."""
    found = get_chat_artifact_file(db_session, artifact_id, None)
    if found is not None and found[0].user_id is not None:
        file = found[1]
        delete_on = (now + HOSTED_PAGE_EXPIRY_WARNING).date()
        create_notification(
            user_id=found[0].user_id,
            notif_type=NotificationType.HOSTED_PAGE_EXPIRING,
            db_session=db_session,
            title=f'Your page "{file.title or file.name}" will be deleted',
            description=(
                f"Nobody has opened it for a while. Open the page before "
                f"{delete_on:%b %-d, %Y} to keep it."
            ),
            # The date makes a later warning for the same page a new one.
            additional_data={
                "artifact_id": str(artifact_id),
                "delete_on": delete_on.isoformat(),
                "link": f"/pages/{artifact_id}",
            },
            autocommit=False,
        )
    mark_hosted_page_warned__no_commit(db_session, artifact_id, now)


@shared_task(
    name=OnyxCeleryTask.CHECK_FOR_UNUSED_HOSTED_PAGES,
    ignore_result=True,
    trail=False,
)
def check_for_unused_hosted_pages(*, tenant_id: str) -> None:
    """Deletes each hosted page that no person opened for the retention
    period, a week after it warned the page's owner. The warning comes first
    in every case, so a shorter period never deletes a page unannounced."""
    retention = load_hosted_page_retention()
    if retention is None:
        return
    now = datetime.now(timezone.utc)
    with get_session_with_current_tenant() as db_session:
        to_warn = get_hosted_pages_to_warn(
            db_session,
            unused_since=now - retention + HOSTED_PAGE_EXPIRY_WARNING,
            limit=_BATCH_SIZE,
        )
        for artifact_id in to_warn:
            _warn_owner__no_commit(db_session, artifact_id, now)
        db_session.commit()
        to_delete = claim_unused_hosted_pages__no_commit(
            db_session,
            unused_since=now - retention,
            warned_before=now - HOSTED_PAGE_EXPIRY_WARNING,
            limit=_BATCH_SIZE,
        )
        db_session.commit()

    deleted: list[UUID] = []
    for artifact_id in to_delete:
        try:
            delete_chat_artifact(artifact_id)
        except Exception:
            # The page is no longer hosted. Its file stays in the chat.
            task_logger.exception(
                f"Could not delete the unused hosted page {artifact_id} "
                f"(tenant {tenant_id})."
            )
            continue
        deleted.append(artifact_id)
    if deleted:
        delete_chat_artifacts_from_index(deleted)
    if to_warn or to_delete:
        task_logger.info(
            f"Unused hosted pages: warned {len(to_warn)}, deleted {len(deleted)} "
            f"of {len(to_delete)} (tenant {tenant_id})."
        )
