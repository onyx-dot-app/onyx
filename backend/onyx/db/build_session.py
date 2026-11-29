"""Database reads of build sessions for the sandbox egress proxy."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.db.models import BuildSession


def get_build_session_id_for_user(
    db_session: Session, session_id: UUID, user_id: UUID
) -> UUID | None:
    stmt = (
        select(BuildSession.id)
        .where(BuildSession.id == session_id)
        .where(BuildSession.user_id == user_id)
    )
    return db_session.scalar(stmt)
