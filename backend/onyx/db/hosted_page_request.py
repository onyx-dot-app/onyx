from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, JsonValue
from sqlalchemy import delete, insert, literal, select
from sqlalchemy.orm import Session

from onyx.db.models import ChatArtifact, HostedPageRequest


class PageRequestPins(BaseModel):
    """What a publish saw of a data request's action and of the own sign-in
    of the page's owner. A workspace-wide connection has no pin."""

    model_config = ConfigDict(frozen=True)

    definition_hash: str
    connection_id: int | None
    connection_enabled_at: datetime | None


class NewPageRequest(BaseModel):
    name: str
    integration_action_id: int
    arguments: dict[str, JsonValue]
    pins: PageRequestPins


def get_page_owner_id(
    db_session: Session, artifact_id: UUID, *, lock: bool = False
) -> UUID | None:
    """The user whose login the page's data requests run on. With `lock`, the
    page's artifact stays locked until the transaction ends, so a publish of a
    file version comes before or after."""
    statement = select(ChatArtifact.user_id).where(ChatArtifact.id == artifact_id)
    if lock:
        statement = statement.with_for_update()
    return db_session.scalar(statement)


def list_page_requests(
    db_session: Session, artifact_id: UUID, version: int
) -> list[HostedPageRequest]:
    return list(
        db_session.scalars(
            select(HostedPageRequest)
            .where(
                HostedPageRequest.artifact_id == artifact_id,
                HostedPageRequest.version == version,
            )
            .order_by(HostedPageRequest.name)
        )
    )


def get_page_request(
    db_session: Session, artifact_id: UUID, version: int, name: str
) -> HostedPageRequest | None:
    return db_session.get(HostedPageRequest, (artifact_id, version, name))


def replace_page_requests__no_commit(
    db_session: Session,
    artifact_id: UUID,
    version: int,
    requests: Sequence[NewPageRequest],
) -> None:
    db_session.execute(
        delete(HostedPageRequest)
        .where(
            HostedPageRequest.artifact_id == artifact_id,
            HostedPageRequest.version == version,
        )
        .execution_options(synchronize_session=False)
    )
    if not requests:
        return
    db_session.execute(
        insert(HostedPageRequest),
        [
            {
                "artifact_id": artifact_id,
                "version": version,
                "name": request.name,
                "integration_action_id": request.integration_action_id,
                "arguments": request.arguments,
                **request.pins.model_dump(),
            }
            for request in requests
        ],
    )


def delete_page_requests__no_commit(db_session: Session, artifact_id: UUID) -> None:
    """Deletes the data requests of every version of the artifact."""
    db_session.execute(
        delete(HostedPageRequest)
        .where(HostedPageRequest.artifact_id == artifact_id)
        .execution_options(synchronize_session=False)
    )


def copy_page_requests__no_commit(
    db_session: Session, artifact_id: UUID, *, from_version: int, to_version: int
) -> None:
    """Gives the new version `to_version` of an artifact the data requests of
    `from_version`, with their pins: a new file version changes no request.
    `from_version` is the version that the page showed, which is the one that
    a publish of a list writes to."""
    copied = [
        HostedPageRequest.name,
        HostedPageRequest.integration_action_id,
        HostedPageRequest.arguments,
        HostedPageRequest.definition_hash,
        HostedPageRequest.connection_id,
        HostedPageRequest.connection_enabled_at,
    ]
    db_session.execute(
        insert(HostedPageRequest).from_select(
            ["artifact_id", "version", *(column.key for column in copied)],
            select(HostedPageRequest.artifact_id, literal(to_version), *copied).where(
                HostedPageRequest.artifact_id == artifact_id,
                HostedPageRequest.version == from_version,
            ),
        )
    )
