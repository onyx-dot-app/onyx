"""Database operations for CLI agent sandbox management."""

import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.db.enums import SandboxStatus
from onyx.db.models import (
    BuildSession,
    ChatSession,
    Sandbox,
    Snapshot,
    User,
)
from onyx.server.features.build.sandbox.snapshot_manager import SnapshotManager
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

_PAT_EXPIRATION_DAYS = 30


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
    with no runtime: a harness sandbox starts its VM on use, and Craft
    provisions its own runtime when it needs one. Creation holds the user-row
    lock that Craft's reservation holds, so the two never insert at once."""
    sandbox = get_sandbox_by_user_id(db_session, user_id)
    if sandbox is not None:
        return sandbox
    # The row lock of `fetch_user_by_id(for_update=True)`.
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


def delete_snapshot(db_session: Session, snapshot_id: UUID) -> bool:
    """Delete a specific snapshot by ID. Returns True if deleted, False if not found."""
    stmt = select(Snapshot).where(Snapshot.id == snapshot_id)
    snapshot = db_session.execute(stmt).scalar_one_or_none()

    if not snapshot:
        return False

    db_session.delete(snapshot)
    db_session.commit()
    return True


def get_user_sandbox_blob_paths(db_session: Session, user_id: UUID) -> list[str]:
    """File store paths of a user's session snapshots and opencode history."""
    paths = list(
        db_session.scalars(
            select(Snapshot.storage_path)
            .join(BuildSession, Snapshot.session_id == BuildSession.id)
            .where(BuildSession.user_id == user_id)
        ).all()
    )
    sandbox_id = db_session.scalar(select(Sandbox.id).where(Sandbox.user_id == user_id))
    if sandbox_id is not None:
        paths.append(
            SnapshotManager.opencode_history_storage_path(
                get_current_tenant_id(), str(sandbox_id)
            )
        )
    return paths


def get_sandbox_purge_targets(
    db_session: Session, user_id: UUID | None = None
) -> dict[UUID, list[UUID]]:
    """Sandbox ID -> its user's build session IDs; one user, or every
    sandbox of the current tenant."""
    stmt = select(Sandbox.id, BuildSession.id).outerjoin(
        BuildSession, BuildSession.user_id == Sandbox.user_id
    )
    if user_id is not None:
        stmt = stmt.where(Sandbox.user_id == user_id)
    targets: dict[UUID, list[UUID]] = {}
    for sandbox_id, session_id in db_session.execute(stmt).all():
        sessions = targets.setdefault(sandbox_id, [])
        if session_id is not None:
            sessions.append(session_id)
    return targets


def get_all_sandbox_ids(db_session: Session) -> list[UUID]:
    return list(db_session.scalars(select(Sandbox.id)).all())


def get_retained_session_ids(
    db_session: Session, session_ids: list[UUID], cutoff: datetime.datetime
) -> set[UUID]:
    """The IDs in `session_ids` that chat retention keeps: an existing chat
    session (the retention task deletes the expired ones), a build session
    with activity since `cutoff`, or a sandbox ID (the session of the
    sandbox's browser profile)."""
    if not session_ids:
        return set()
    profiles = db_session.scalars(
        select(Sandbox.id).where(Sandbox.id.in_(session_ids))
    ).all()
    chats = db_session.scalars(
        select(ChatSession.id).where(ChatSession.id.in_(session_ids))
    ).all()
    builds = db_session.scalars(
        select(BuildSession.id).where(
            BuildSession.id.in_(session_ids),
            BuildSession.last_activity_at >= cutoff,
        )
    ).all()
    return {*chats, *builds, *profiles}
