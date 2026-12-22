"""Reads of a personal index credential: the integration connection that it
references, and the template that its user pair is on. Used by the token
source (``onyx/connectors/personal_index/token_source.py``)."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.db.enums import CCPairRole
from onyx.db.models import (
    Connector,
    ConnectorCredentialPair,
    Credential,
    IntegrationConnection,
)


def get_credential_connection_id(db_session: Session, credential_id: int) -> int | None:
    """The credential's ``integration_connection_id``; None when the link is
    NULL or the credential is gone."""
    return db_session.scalar(
        select(Credential.integration_connection_id).where(
            Credential.id == credential_id
        )
    )


def get_credential_integration_id(
    db_session: Session, credential_id: int
) -> int | None:
    """The integration of the credential's connection or, when the link is
    NULL, of the template that the credential's user pair is on."""
    integration_id = db_session.scalar(
        select(IntegrationConnection.integration_id)
        .join(
            Credential,
            Credential.integration_connection_id == IntegrationConnection.id,
        )
        .where(Credential.id == credential_id)
    )
    if integration_id is not None:
        return integration_id
    return db_session.scalar(
        select(Connector.integration_id)
        .join(
            ConnectorCredentialPair,
            ConnectorCredentialPair.connector_id == Connector.id,
        )
        .where(
            ConnectorCredentialPair.credential_id == credential_id,
            ConnectorCredentialPair.role == CCPairRole.USER,
        )
        .limit(1)
    )


def credential_has_user_pair(db_session: Session, credential_id: int) -> bool:
    """True when a user pair (role USER, any status) uses the credential."""
    return (
        db_session.scalar(
            select(ConnectorCredentialPair.id)
            .where(
                ConnectorCredentialPair.credential_id == credential_id,
                ConnectorCredentialPair.role == CCPairRole.USER,
            )
            .limit(1)
        )
        is not None
    )
