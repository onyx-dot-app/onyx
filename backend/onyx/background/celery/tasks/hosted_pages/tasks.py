from datetime import datetime, timedelta, timezone
from functools import partial
from uuid import UUID

from celery import shared_task
from sqlalchemy.orm import Session

from onyx.background.celery.apps.app_base import task_logger
from onyx.configs.constants import OnyxCeleryTask
from onyx.db.chat import delete_chat_artifact, delete_chat_artifact_files
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.hosted_page import (
    HOSTED_PAGE_EXPIRY_WARNING,
    end_all_expiry_warnings__no_commit,
    get_hosted_pages_to_delete,
    get_old_page_version_files,
    lock_hosted_page_due_for_delete,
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


def _delete_old_page_versions(db_session: Session, tenant_id: str) -> int:
    """Deletes the versions of hosted pages past the newest that a page keeps,
    and returns how many it found. A version whose delete fails stays, so the
    next run finds it again."""
    old_files = get_old_page_version_files(db_session, _BATCH_SIZE)
    # No transaction stays open over the file deletes.
    db_session.rollback()
    try:
        delete_chat_artifact_files(old_files)
    except Exception:
        task_logger.exception(
            f"Could not delete every old version of the hosted pages "
            f"(tenant {tenant_id})."
        )
    return len(old_files)


@shared_task(
    name=OnyxCeleryTask.CHECK_FOR_UNUSED_HOSTED_PAGES,
    ignore_result=True,
    trail=False,
)
def check_for_unused_hosted_pages(*, tenant_id: str) -> None:
    """Deletes each hosted page that no person opened for the retention
    period, a week after it warned the page's owner. The warning week comes
    first in every case, so a shorter period deletes no page unannounced. It
    also deletes the versions of a hosted page past the newest that it keeps."""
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
                try:
                    # The check holds the page's row lock through the delete,
                    # so an open either comes first and keeps the page, or
                    # waits and finds no page.
                    deleted_versions = delete_chat_artifact(
                        artifact_id,
                        only_if=partial(
                            lock_hosted_page_due_for_delete,
                            artifact_id=artifact_id,
                            unused_since=unused_since,
                            now=now,
                        ),
                    )
                except Exception:
                    # The page stays hosted and due, so the next run tries again.
                    task_logger.exception(
                        f"Could not delete the unused hosted page {artifact_id} "
                        f"(tenant {tenant_id})."
                    )
                    continue
                if deleted_versions is None:
                    continue
                deleted.append(artifact_id)
                withdraw_expiry_warning__no_commit(db_session, artifact_id)
                db_session.commit()
        finally:
            # Also when a later page raised: no later run knows these pages.
            delete_chat_artifacts_from_index(deleted)
        old_versions = _delete_old_page_versions(db_session, tenant_id)
    if warned or to_delete or old_versions:
        task_logger.info(
            f"Unused hosted pages: warned {len(warned)}, deleted {len(deleted)} "
            f"of {len(to_delete)}, old versions {old_versions} (tenant {tenant_id})."
        )
