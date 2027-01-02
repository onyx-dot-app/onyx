"""Read-only queries on personal index templates and their pairs.

A template is a connector with pairing_mode PER_USER. A user pair is a cc-pair
with role USER on a template; a content pair has role CONTENT. A pair in
DELETING does not count as the live pair: the partial unique indexes skip it,
so a user can connect again while the old pair is deleted.
"""

from uuid import UUID

from sqlalchemy import exists, or_, select
from sqlalchemy.orm import Session

from onyx.db.enums import CCPairRole, ConnectorCredentialPairStatus, PairingMode
from onyx.db.models import (
    Connector,
    ConnectorCredentialPair,
    Credential,
    IntegrationConnection,
)


def is_template(connector: Connector) -> bool:
    return connector.pairing_mode == PairingMode.PER_USER


def get_template_user_pairs(
    db_session: Session, connector_id: int, include_deleting: bool = False
) -> list[ConnectorCredentialPair]:
    stmt = select(ConnectorCredentialPair).where(
        ConnectorCredentialPair.connector_id == connector_id,
        ConnectorCredentialPair.role == CCPairRole.USER,
    )
    if not include_deleting:
        stmt = stmt.where(
            ConnectorCredentialPair.status != ConnectorCredentialPairStatus.DELETING
        )
    return list(db_session.scalars(stmt.order_by(ConnectorCredentialPair.id)))


def get_user_pair(
    db_session: Session, connector_id: int, user_id: UUID
) -> ConnectorCredentialPair | None:
    """The user's live pair on the template. uq_cc_pair_user_per_connector
    allows at most one."""
    return db_session.scalars(
        select(ConnectorCredentialPair).where(
            ConnectorCredentialPair.connector_id == connector_id,
            ConnectorCredentialPair.creator_id == user_id,
            ConnectorCredentialPair.role == CCPairRole.USER,
            ConnectorCredentialPair.status != ConnectorCredentialPairStatus.DELETING,
        )
    ).one_or_none()


def get_content_pair(
    db_session: Session, connector_id: int
) -> ConnectorCredentialPair | None:
    """The template's live content pair. uq_cc_pair_content_per_connector
    allows at most one."""
    return db_session.scalars(
        select(ConnectorCredentialPair).where(
            ConnectorCredentialPair.connector_id == connector_id,
            ConnectorCredentialPair.role == CCPairRole.CONTENT,
            ConnectorCredentialPair.status != ConnectorCredentialPairStatus.DELETING,
        )
    ).one_or_none()


def get_user_pairs_for_connection(
    db_session: Session, integration_id: int, user_id: UUID
) -> list[ConnectorCredentialPair]:
    """The user's live pairs that read the user's connection on the
    integration. This includes pairs whose credential lost its link because
    the connection row was deleted (integration_connection_id is SET NULL), so
    a reconnect can link them again."""
    user_connection_ids = select(IntegrationConnection.id).where(
        IntegrationConnection.integration_id == integration_id,
        IntegrationConnection.user_id == user_id,
    )
    stmt = (
        select(ConnectorCredentialPair)
        .join(Credential, Credential.id == ConnectorCredentialPair.credential_id)
        .join(Connector, Connector.id == ConnectorCredentialPair.connector_id)
        .where(
            ConnectorCredentialPair.role == CCPairRole.USER,
            ConnectorCredentialPair.status != ConnectorCredentialPairStatus.DELETING,
            or_(
                Credential.integration_connection_id.in_(user_connection_ids),
                (Credential.integration_connection_id.is_(None))
                & (Connector.integration_id == integration_id)
                & (ConnectorCredentialPair.creator_id == user_id),
            ),
        )
        .order_by(ConnectorCredentialPair.id)
    )
    return list(db_session.scalars(stmt))


def any_pair_or_connector_needs_recheck(db_session: Session) -> bool:
    """Whether a user or content pair (in any status) or a connector with
    search_time_check exists: their documents can need the personal index
    re-check."""
    return bool(
        db_session.scalar(
            select(
                or_(
                    exists().where(ConnectorCredentialPair.role != CCPairRole.STANDARD),
                    exists().where(Connector.search_time_check.is_(True)),
                )
            )
        )
    )
