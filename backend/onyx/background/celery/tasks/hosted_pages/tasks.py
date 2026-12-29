from datetime import datetime, timedelta, timezone
from uuid import UUID

from celery import shared_task
from sqlalchemy.orm import Session

from onyx.background.celery.apps.app_base import task_logger
from onyx.configs.constants import OnyxCeleryTask
from onyx.db.chat import delete_chat_artifact
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.hosted_page import (
    HOSTED_PAGE_EXPIRY_WARNING,
    claim_hosted_page_for_delete,
    end_all_expiry_warnings__no_commit,
    get_hosted_pages_to_delete,
    host_page_again,
    notify_page_owner__no_commit,
    warn_unused_hosted_pages__no_commit,
    withdraw_expiry_warning__no_commit,
)
from onyx.indexing.chat_artifact_index import delete_chat_artifacts_from_index
from onyx.server.settings.store import load_settings

_BATCH_SIZE = 100


def _warn_owner__no_commit(
    db_session: Session, artifact_id: UUID, tenant_id: str
) -> bool:
    """Whether the page's owner now has the warning. A page without the
    notification is not deleted, and it is warned again when the warning
    time that it keeps lapses."""
    try:
        with db_session.begin_nested():
            return notify_page_owner__no_commit(db_session, artifact_id)
    except Exception:
        task_logger.exception(
            f"Could not warn the owner of the unused hosted page {artifact_id} "
            f"(tenant {tenant_id})."
        )
        return False


@shared_task(
    name=OnyxCeleryTask.CHECK_FOR_UNUSED_HOSTED_PAGES,
    ignore_result=True,
    trail=False,
)
def check_for_unused_hosted_pages(*, tenant_id: str) -> None:
    """Deletes each hosted page that no person opened for the retention
    period, a week after it warned the page's owner. The warning week comes
    first in every case, so a shorter period deletes no page unannounced."""
    try:
        settings = load_settings(raise_on_error=True)
    except Exception:
        task_logger.exception(
            f"Could not load the settings, so no unused hosted page is deleted "
            f"(tenant {tenant_id})."
        )
        return
    now = datetime.now(timezone.utc)
    unused_since = now - timedelta(days=settings.hosted_page_retention_days)
    with get_session_with_current_tenant() as db_session:
        if not settings.hosted_pages_enabled:
            # Nobody can open a page now, so no warning week may run out.
            end_all_expiry_warnings__no_commit(db_session)
            db_session.commit()
            return
        warned = [
            artifact_id
            for artifact_id in warn_unused_hosted_pages__no_commit(
                db_session,
                unused_since=unused_since + HOSTED_PAGE_EXPIRY_WARNING,
                now=now,
                limit=_BATCH_SIZE,
            )
            if _warn_owner__no_commit(db_session, artifact_id, tenant_id)
        ]
        db_session.commit()
        to_delete = get_hosted_pages_to_delete(
            db_session, unused_since=unused_since, now=now, limit=_BATCH_SIZE
        )

        deleted: list[UUID] = []
        try:
            for artifact_id in to_delete:
                # Its owner can open the page while earlier pages are deleted.
                claimed = claim_hosted_page_for_delete(
                    db_session, artifact_id, unused_since=unused_since, now=now
                )
                if claimed is None:
                    continue
                try:
                    delete_chat_artifact(artifact_id)
                except Exception:
                    task_logger.exception(
                        f"Could not delete the unused hosted page {artifact_id} "
                        f"(tenant {tenant_id})."
                    )
                    # Hosted and due again, so the next run tries again.
                    host_page_again(db_session, artifact_id, claimed)
                    continue
                deleted.append(artifact_id)
                withdraw_expiry_warning__no_commit(db_session, artifact_id)
                db_session.commit()
        finally:
            # Also when a later page raised: no later run knows these pages.
            delete_chat_artifacts_from_index(deleted)
    if warned or to_delete:
        task_logger.info(
            f"Unused hosted pages: warned {len(warned)}, deleted {len(deleted)} "
            f"of {len(to_delete)} (tenant {tenant_id})."
        )
