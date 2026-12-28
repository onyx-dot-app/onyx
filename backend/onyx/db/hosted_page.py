"""DB operations for hosted pages: the chat artifacts that their owners host.

Functions here never commit.
"""

from uuid import UUID

from sqlalchemy import delete, exists, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from onyx.db.models import HostedPage


def host_chat_artifact__no_commit(db_session: Session, artifact_id: UUID) -> None:
    db_session.execute(
        insert(HostedPage).values(artifact_id=artifact_id).on_conflict_do_nothing()
    )


def stop_hosting_chat_artifact__no_commit(
    db_session: Session, artifact_id: UUID
) -> None:
    db_session.execute(delete(HostedPage).where(HostedPage.artifact_id == artifact_id))


def is_hosted_page(db_session: Session, artifact_id: UUID) -> bool:
    return bool(
        db_session.scalar(select(exists().where(HostedPage.artifact_id == artifact_id)))
    )
