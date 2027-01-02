from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, JsonValue
from sqlalchemy import case, delete, insert, literal, select, tuple_, update
from sqlalchemy.orm import Session

from onyx.db.models import (
    ChatArtifact,
    HostedPageRequest,
    Integration,
    IntegrationAction,
)


class PageRequestPins(BaseModel):
    """What a publish saw of a data request's action, of the page's owner
    and of the owner's own sign-in. A workspace-wide connection has no pin."""

    model_config = ConfigDict(frozen=True)

    # None: the request waits for the page's owner, who turns it on.
    owner_id: UUID | None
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


def page_requests_wait_for_owner(
    db_session: Session, artifact_id: UUID, version: int, owner_id: UUID
) -> bool:
    """Whether the version has a data request that was published for another
    owner's login than `owner_id`, or for none."""
    return (
        db_session.scalar(
            select(HostedPageRequest.name)
            .where(
                HostedPageRequest.artifact_id == artifact_id,
                HostedPageRequest.version == version,
                HostedPageRequest.owner_id.is_distinct_from(owner_id),
            )
            .limit(1)
        )
        is not None
    )


def get_page_integration_names(
    db_session: Session, versions: dict[UUID, int]
) -> dict[UUID, list[str]]:
    """The names of the integrations that the data requests of each page's
    version read, in order. `versions` gives the version of each page."""
    names: dict[UUID, list[str]] = {artifact_id: [] for artifact_id in versions}
    if not versions:
        return names
    for artifact_id, name in db_session.execute(
        select(HostedPageRequest.artifact_id, Integration.name)
        .join(
            IntegrationAction,
            IntegrationAction.id == HostedPageRequest.integration_action_id,
        )
        .join(Integration, Integration.id == IntegrationAction.integration_id)
        .where(
            tuple_(HostedPageRequest.artifact_id, HostedPageRequest.version).in_(
                list(versions.items())
            )
        )
        .distinct()
        .order_by(Integration.name)
    ):
        names[artifact_id].append(name)
    return names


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


def unpin_page_requests_owner__no_commit(
    db_session: Session, artifact_id: UUID
) -> None:
    """Takes the owner off the data requests of every version of the artifact,
    so none runs until the page's owner turns them on."""
    db_session.execute(
        update(HostedPageRequest)
        .where(HostedPageRequest.artifact_id == artifact_id)
        .values(owner_id=None)
        .execution_options(synchronize_session=False)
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
        HostedPageRequest.owner_id,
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


def copy_page_requests_to_page__no_commit(
    db_session: Session,
    *,
    from_artifact_id: UUID,
    from_version: int,
    to_artifact_id: UUID,
    to_version: int,
    owner_id: UUID,
) -> None:
    """Gives version `to_version` of another page, which `owner_id` owns, the
    data requests of a page's version. A request that this owner approved
    keeps its approval. Every other request waits for this owner, who turns
    it on, so no request runs on a login whose user did not approve it."""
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
            ["artifact_id", "version", "owner_id", *(column.key for column in copied)],
            select(
                literal(to_artifact_id),
                literal(to_version),
                case((HostedPageRequest.owner_id == owner_id, literal(owner_id))),
                *copied,
            ).where(
                HostedPageRequest.artifact_id == from_artifact_id,
                HostedPageRequest.version == from_version,
            ),
        )
    )
