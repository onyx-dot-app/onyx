"""Database operations for user sandboxes."""

import datetime
from uuid import UUID

from sqlalchemy import case, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from onyx.db.enums import SandboxStatus
from onyx.db.models import (
    ChatSession,
    Sandbox,
    SandboxArchiveCleanup,
    SandboxPurgeRequest,
    SandboxSessionCleanup,
    User,
)
from onyx.server.features.sandbox.snapshot_manager import sandbox_blob_prefix
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()


def create_sandbox__no_commit(
    db_session: Session,
    user_id: UUID,
) -> Sandbox:
    """Create a new sandbox record for a user.

    Sets last_heartbeat to now so that:
    1. The sandbox has a proper idle timeout baseline from creation
    2. Long-running provisioning doesn't cause the sandbox to appear "old"
       when it transitions to RUNNING

    NOTE: This function uses flush() instead of commit(). The caller is
    responsible for committing the transaction when ready.
    """
    sandbox = Sandbox(
        user_id=user_id,
        status=SandboxStatus.PROVISIONING,
        last_heartbeat=datetime.datetime.now(datetime.timezone.utc),
    )
    db_session.add(sandbox)
    db_session.flush()
    return sandbox


def get_sandbox_by_user_id(db_session: Session, user_id: UUID) -> Sandbox | None:
    """Get sandbox by user ID (primary lookup method)."""
    stmt = select(Sandbox).where(Sandbox.user_id == user_id)
    return db_session.execute(stmt).scalar_one_or_none()


def get_sandbox_id_by_user_id(db_session: Session, user_id: UUID) -> UUID | None:
    return db_session.scalar(select(Sandbox.id).where(Sandbox.user_id == user_id))


def get_or_create_sandbox(db_session: Session, user_id: UUID) -> Sandbox:
    """The user's sandbox row, created when missing. A new row is TERMINATED,
    with no runtime: a harness sandbox starts its VM on use. Creation holds
    the user-row lock, so two callers never insert at once."""
    sandbox = get_sandbox_by_user_id(db_session, user_id)
    if sandbox is not None:
        return sandbox
    db_session.execute(
        select(User.id)  # ty: ignore[no-matching-overload]
        .where(User.id == user_id)
        .with_for_update()
    )
    sandbox = get_sandbox_by_user_id(db_session, user_id)
    if sandbox is None:
        sandbox = Sandbox(user_id=user_id, status=SandboxStatus.TERMINATED)
        db_session.add(sandbox)
    db_session.commit()
    return sandbox


def get_sandbox_owner_id(db_session: Session, sandbox_id: UUID) -> UUID | None:
    return db_session.scalar(select(Sandbox.user_id).where(Sandbox.id == sandbox_id))


def get_sandbox_by_id(db_session: Session, sandbox_id: UUID) -> Sandbox | None:
    """Get sandbox by its ID."""
    stmt = select(Sandbox).where(Sandbox.id == sandbox_id)
    return db_session.execute(stmt).scalar_one_or_none()


def get_user_sandbox_blob_prefixes(db_session: Session, user_id: UUID) -> list[str]:
    """File store prefix of the blobs that Craft stored for the user's
    sandbox; empty when the user has no sandbox."""
    sandbox_id = db_session.scalar(select(Sandbox.id).where(Sandbox.user_id == user_id))
    if sandbox_id is None:
        return []
    return [sandbox_blob_prefix(get_current_tenant_id(), str(sandbox_id))]


def get_sandbox_purge_targets(
    db_session: Session, user_id: UUID | None = None
) -> list[UUID]:
    """Sandbox IDs to purge: one user's, or every sandbox of the current
    tenant."""
    stmt = select(Sandbox.id)
    if user_id is not None:
        stmt = stmt.where(Sandbox.user_id == user_id)
    return list(db_session.scalars(stmt).all())


def get_all_sandbox_ids(db_session: Session) -> list[UUID]:
    return list(db_session.scalars(select(Sandbox.id)).all())


def get_retained_session_ids(db_session: Session, session_ids: list[UUID]) -> set[UUID]:
    """The IDs in `session_ids` that chat retention keeps: an existing chat
    session (the retention task deletes the expired ones), or a sandbox ID
    (the session of the sandbox's browser profile)."""
    if not session_ids:
        return set()
    profiles = db_session.scalars(
        select(Sandbox.id).where(Sandbox.id.in_(session_ids))
    ).all()
    chats = db_session.scalars(
        select(ChatSession.id).where(ChatSession.id.in_(session_ids))
    ).all()
    return {*chats, *profiles}


def schedule_archive_deletes__no_commit(
    db_session: Session,
    file_ids: list[str],
    delete_after: datetime.datetime,
    session_id: UUID | None = None,
) -> None:
    """A row without a session wins and keeps the earlier time: a delete
    request must not wait for a save. Two rows of a session keep the later
    time, so the row is due after the later save has ended."""
    if not file_ids:
        return
    stmt = pg_insert(SandboxArchiveCleanup).values(
        [
            {"file_id": f, "delete_after": delete_after, "session_id": session_id}
            for f in sorted(set(file_ids))
        ]
    )
    without_session = SandboxArchiveCleanup.session_id.is_(
        None
    ) | stmt.excluded.session_id.is_(None)
    db_session.execute(
        stmt.on_conflict_do_update(
            index_elements=[SandboxArchiveCleanup.file_id],
            set_={
                "delete_after": case(
                    (
                        without_session,
                        func.least(
                            SandboxArchiveCleanup.delete_after,
                            stmt.excluded.delete_after,
                        ),
                    ),
                    else_=func.greatest(
                        SandboxArchiveCleanup.delete_after,
                        stmt.excluded.delete_after,
                    ),
                ),
                "session_id": case(
                    (without_session, None), else_=stmt.excluded.session_id
                ),
            },
        )
    )


def remove_archive_cleanup__no_commit(
    db_session: Session,
    file_id: str,
    session_id: UUID | None = None,
    delete_after: datetime.datetime | None = None,
) -> None:
    """With `session_id`, only that session's row goes: a delete request
    written since stays. With `delete_after`, only a row that still has that
    time goes: a save that wrote the row again since keeps it."""
    stmt = delete(SandboxArchiveCleanup).where(SandboxArchiveCleanup.file_id == file_id)
    if session_id is not None:
        stmt = stmt.where(SandboxArchiveCleanup.session_id == session_id)
    if delete_after is not None:
        stmt = stmt.where(SandboxArchiveCleanup.delete_after == delete_after)
    db_session.execute(stmt)


def postpone_archive_cleanup__no_commit(
    db_session: Session,
    file_id: str,
    session_id: UUID | None,
    observed_delete_after: datetime.datetime,
    delete_after: datetime.datetime,
) -> None:
    """Only the row that the task read: a row written again since keeps its
    own time."""
    db_session.execute(
        update(SandboxArchiveCleanup)
        .where(
            SandboxArchiveCleanup.file_id == file_id,
            SandboxArchiveCleanup.session_id.is_(None)
            if session_id is None
            else SandboxArchiveCleanup.session_id == session_id,
            SandboxArchiveCleanup.delete_after == observed_delete_after,
        )
        .values(delete_after=delete_after)
    )


def get_due_archive_cleanups(
    db_session: Session, now: datetime.datetime, limit: int
) -> list[tuple[str, UUID | None, datetime.datetime]]:
    rows = db_session.execute(
        select(
            SandboxArchiveCleanup.file_id,
            SandboxArchiveCleanup.session_id,
            SandboxArchiveCleanup.delete_after,
        )
        .where(SandboxArchiveCleanup.delete_after <= now)
        .order_by(SandboxArchiveCleanup.delete_after)
        .limit(limit)
    ).all()
    return [(row.file_id, row.session_id, row.delete_after) for row in rows]


def add_sandbox_purge_requests__no_commit(
    db_session: Session, sandbox_ids: list[UUID], purge_after: datetime.datetime
) -> None:
    if not sandbox_ids:
        return
    db_session.execute(
        pg_insert(SandboxPurgeRequest)
        .values([{"sandbox_id": s, "purge_after": purge_after} for s in sandbox_ids])
        .on_conflict_do_nothing(index_elements=[SandboxPurgeRequest.sandbox_id])
    )


def remove_sandbox_purge_request__no_commit(
    db_session: Session, sandbox_id: UUID
) -> None:
    db_session.execute(
        delete(SandboxPurgeRequest).where(SandboxPurgeRequest.sandbox_id == sandbox_id)
    )


def postpone_sandbox_purge_request__no_commit(
    db_session: Session, sandbox_id: UUID, purge_after: datetime.datetime
) -> None:
    db_session.execute(
        update(SandboxPurgeRequest)
        .where(SandboxPurgeRequest.sandbox_id == sandbox_id)
        .values(purge_after=purge_after)
    )


def get_due_sandbox_purge_requests(
    db_session: Session, now: datetime.datetime
) -> list[UUID]:
    return list(
        db_session.scalars(
            select(SandboxPurgeRequest.sandbox_id)
            .where(SandboxPurgeRequest.purge_after <= now)
            .order_by(SandboxPurgeRequest.purge_after)
        ).all()
    )


def add_session_cleanups__no_commit(
    db_session: Session, session_ids: list[UUID], resolve_after: datetime.datetime
) -> None:
    if not session_ids:
        return
    db_session.execute(
        pg_insert(SandboxSessionCleanup)
        .values(
            [
                {"session_id": s, "resolve_after": resolve_after}
                for s in sorted(set(session_ids))
            ]
        )
        .on_conflict_do_nothing(index_elements=[SandboxSessionCleanup.session_id])
    )


def remove_session_cleanup__no_commit(db_session: Session, session_id: UUID) -> None:
    db_session.execute(
        delete(SandboxSessionCleanup).where(
            SandboxSessionCleanup.session_id == session_id
        )
    )


def postpone_session_cleanup__no_commit(
    db_session: Session, session_id: UUID, resolve_after: datetime.datetime
) -> None:
    db_session.execute(
        update(SandboxSessionCleanup)
        .where(SandboxSessionCleanup.session_id == session_id)
        .values(resolve_after=resolve_after)
    )


def get_due_session_cleanups(
    db_session: Session, now: datetime.datetime, limit: int
) -> list[UUID]:
    return list(
        db_session.scalars(
            select(SandboxSessionCleanup.session_id)
            .where(SandboxSessionCleanup.resolve_after <= now)
            .order_by(SandboxSessionCleanup.resolve_after)
            .limit(limit)
        ).all()
    )
