from collections.abc import Sequence
from uuid import UUID

from pydantic import BaseModel, JsonValue
from sqlalchemy import delete, insert, literal, select, tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session
from sqlalchemy.sql import func

from onyx.db.models import (
    HostedPageRequest,
    HostedPageRequestApproval,
    Integration,
    IntegrationAction,
)


class NewPageRequest(BaseModel):
    name: str
    integration_action_id: int
    arguments: dict[str, JsonValue]
    # What the publish saw of the action.
    definition_hash: str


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
            # `replace_page_requests__no_commit` writes past the session, which
            # can hold the rows of the list before it.
            .execution_options(populate_existing=True)
        )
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
                "definition_hash": request.definition_hash,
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
    db_session: Session,
    *,
    from_artifact_id: UUID,
    from_version: int,
    to_artifact_id: UUID,
    to_version: int,
) -> None:
    """Gives version `to_version` of an artifact the data requests of a
    version, of the same artifact or of another one."""
    copied = [
        HostedPageRequest.name,
        HostedPageRequest.integration_action_id,
        HostedPageRequest.arguments,
        HostedPageRequest.definition_hash,
    ]
    db_session.execute(
        insert(HostedPageRequest).from_select(
            ["artifact_id", "version", *(column.key for column in copied)],
            select(literal(to_artifact_id), literal(to_version), *copied).where(
                HostedPageRequest.artifact_id == from_artifact_id,
                HostedPageRequest.version == from_version,
            ),
        )
    )


def get_page_request_integration_ids(
    db_session: Session, artifact_id: UUID, version: int
) -> dict[str, int]:
    """The integration of each data request of the version, by the request's
    name. A request whose action is gone has none."""
    return dict(
        db_session.execute(
            select(HostedPageRequest.name, IntegrationAction.integration_id)
            .join(
                IntegrationAction,
                IntegrationAction.id == HostedPageRequest.integration_action_id,
            )
            .where(
                HostedPageRequest.artifact_id == artifact_id,
                HostedPageRequest.version == version,
            )
        )
        .tuples()
        .all()
    )


def get_approval_hash(
    db_session: Session, artifact_id: UUID, user_id: UUID
) -> str | None:
    """The digest of what the user approved for the page, or None for no
    approval."""
    return db_session.scalar(
        select(HostedPageRequestApproval.approval_hash).where(
            HostedPageRequestApproval.artifact_id == artifact_id,
            HostedPageRequestApproval.user_id == user_id,
        )
    )


def approve_page_requests__no_commit(
    db_session: Session, artifact_id: UUID, user_id: UUID, approval_hash: str
) -> None:
    """Records the user's approval with this digest for the page, in place
    of the user's approval before it."""
    statement = pg_insert(HostedPageRequestApproval).values(
        artifact_id=artifact_id, user_id=user_id, approval_hash=approval_hash
    )
    db_session.execute(
        statement.on_conflict_do_update(
            index_elements=[
                HostedPageRequestApproval.user_id,
                HostedPageRequestApproval.artifact_id,
            ],
            set_={
                "approval_hash": statement.excluded.approval_hash,
                "approved_at": func.now(),
            },
        )
    )
