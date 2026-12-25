"""Queries and writes of the member side of the personal index: which
templates a user may connect, the user's own pair on each, and the template
credential that links the pair to the user's integration connection."""

from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.db.enums import (
    CCPairRole,
    ConnectorCredentialPairStatus,
    IntegrationConnectionStatus,
    PairingMode,
)
from onyx.db.models import (
    Connector,
    Connector__ConnectGroup,
    ConnectorCredentialPair,
    Credential,
    DocumentSet__Connector,
    Integration,
    IntegrationConnection,
    User__UserGroup,
)


class MemberPairRow(BaseModel):
    """The user's live pair on a template, with what its state needs."""

    cc_pair_id: int
    connector_id: int
    credential_id: int
    status: ConnectorCredentialPairStatus
    in_repeated_error_state: bool
    last_successful_index_time_set: bool
    docs_indexed: int
    hidden_from_chat: bool
    connection_status: IntegrationConnectionStatus | None


def fetch_open_templates(db_session: Session) -> list[tuple[Connector, int, str]]:
    """Templates not being deleted, with their integration's ID and name.
    Who may connect each is checked by the caller."""
    rows = db_session.execute(
        select(Connector, Integration.id, Integration.name)
        .join(Integration, Integration.id == Connector.integration_id)
        .where(
            Connector.pairing_mode == PairingMode.PER_USER,
            Connector.deleting_at.is_(None),
        )
        .order_by(Connector.name, Connector.id)
    ).all()
    return [
        (connector, integration_id, name) for connector, integration_id, name in rows
    ]


def user_in_connect_groups(
    db_session: Session, user_id: UUID, connector_ids: list[int]
) -> set[int]:
    """The templates (of ``connector_ids``) that list a group of the user."""
    if not connector_ids:
        return set()
    return set(
        db_session.scalars(
            select(Connector__ConnectGroup.connector_id)
            .join(
                User__UserGroup,
                User__UserGroup.user_group_id == Connector__ConnectGroup.user_group_id,
            )
            .where(
                Connector__ConnectGroup.connector_id.in_(connector_ids),
                User__UserGroup.user_id == user_id,
            )
        )
    )


def fetch_member_pairs(
    db_session: Session, user_id: UUID, connector_ids: list[int] | None = None
) -> dict[int, MemberPairRow]:
    """The user's live pair on each template, by connector ID."""
    stmt = (
        select(ConnectorCredentialPair, IntegrationConnection.status)
        .join(Credential, Credential.id == ConnectorCredentialPair.credential_id)
        .outerjoin(
            IntegrationConnection,
            IntegrationConnection.id == Credential.integration_connection_id,
        )
        .where(
            ConnectorCredentialPair.creator_id == user_id,
            ConnectorCredentialPair.role == CCPairRole.USER,
            ConnectorCredentialPair.status != ConnectorCredentialPairStatus.DELETING,
        )
    )
    if connector_ids is not None:
        stmt = stmt.where(ConnectorCredentialPair.connector_id.in_(connector_ids))
    return {
        cc_pair.connector_id: MemberPairRow(
            cc_pair_id=cc_pair.id,
            connector_id=cc_pair.connector_id,
            credential_id=cc_pair.credential_id,
            status=cc_pair.status,
            in_repeated_error_state=cc_pair.in_repeated_error_state,
            last_successful_index_time_set=cc_pair.last_successful_index_time
            is not None,
            docs_indexed=cc_pair.total_docs_indexed,
            hidden_from_chat=cc_pair.hidden_from_chat,
            connection_status=connection_status,
        )
        for cc_pair, connection_status in db_session.execute(stmt).all()
    }


def fetch_document_set_template_ids_for_sets(
    db_session: Session, document_set_ids: list[int]
) -> set[int]:
    if not document_set_ids:
        return set()
    return set(
        db_session.scalars(
            select(DocumentSet__Connector.connector_id).where(
                DocumentSet__Connector.document_set_id.in_(document_set_ids)
            )
        )
    )


def insert_template_credential__no_commit(
    db_session: Session, connector: Connector, user_id: UUID, connection_id: int
) -> Credential:
    """The user's credential for a template: no secret, a link to the user's
    integration connection, and the template's source (contracts 6.14)."""
    credential = Credential(
        source=connector.source,
        credential_json=None,
        user_id=user_id,
        admin_public=False,
        integration_connection_id=connection_id,
    )
    db_session.add(credential)
    db_session.flush()
    return credential


def relink_credential__no_commit(
    db_session: Session, credential_id: int, connection_id: int
) -> None:
    credential = db_session.get(Credential, credential_id)
    if credential is not None:
        credential.integration_connection_id = connection_id


def set_hidden_from_chat__no_commit(
    db_session: Session, cc_pair_id: int, hidden: bool
) -> None:
    cc_pair = db_session.scalars(
        select(ConnectorCredentialPair)
        .where(ConnectorCredentialPair.id == cc_pair_id)
        .with_for_update()
    ).one()
    cc_pair.hidden_from_chat = hidden


def fetch_live_user_pair_ids_for_user(db_session: Session, user_id: UUID) -> list[int]:
    """The user's user pairs that are not DELETING, on every template."""
    return list(
        db_session.scalars(
            select(ConnectorCredentialPair.id)
            .where(
                ConnectorCredentialPair.creator_id == user_id,
                ConnectorCredentialPair.role == CCPairRole.USER,
                ConnectorCredentialPair.status
                != ConnectorCredentialPairStatus.DELETING,
            )
            .order_by(ConnectorCredentialPair.id)
        )
    )


def lock_user_connections__no_commit(db_session: Session, user_id: UUID) -> None:
    """Row-locks (FOR UPDATE) every integration connection of the user, in id
    order. A connect holds the user's connection row while it links a pair,
    so a deactivation or user delete that holds them all lists every pair."""
    db_session.execute(
        select(IntegrationConnection.id)
        .where(IntegrationConnection.user_id == user_id)
        .order_by(IntegrationConnection.id)
        .with_for_update()
    ).all()
