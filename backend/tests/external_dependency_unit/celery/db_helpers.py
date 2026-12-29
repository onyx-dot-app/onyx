"""Database rows for the document fetching and processing priority tests."""

from datetime import datetime
from uuid import uuid4

from sqlalchemy.orm import Session

from onyx.configs.constants import DocumentSource
from onyx.connectors.models import InputType
from onyx.db.enums import (
    AccessType,
    ConnectorCredentialPairStatus,
    IndexModelStatus,
)
from onyx.db.models import (
    Connector,
    ConnectorCredentialPair,
    Credential,
    SearchSettings,
)


def create_test_connector(db_session: Session, name: str) -> Connector:
    """Create a test connector with all required fields."""
    connector = Connector(
        name=name,
        source=DocumentSource.FILE,
        input_type=InputType.LOAD_STATE,
        connector_specific_config={},
        refresh_freq=3600,
    )
    db_session.add(connector)
    db_session.commit()
    db_session.refresh(connector)
    return connector


def create_test_credential(db_session: Session) -> Credential:
    """Create a test credential with all required fields."""
    credential = Credential(
        name=f"test_credential_{uuid4().hex[:8]}",
        source=DocumentSource.FILE,
        credential_json={},
        admin_public=True,
    )
    db_session.add(credential)
    db_session.commit()
    db_session.refresh(credential)
    return credential


def create_test_cc_pair(
    db_session: Session,
    connector: Connector,
    credential: Credential,
    status: ConnectorCredentialPairStatus,
    name: str,
    last_successful_index_time: datetime | None = None,
) -> ConnectorCredentialPair:
    """Create a connector credential pair with the specified status."""
    cc_pair = ConnectorCredentialPair(
        name=name,
        connector_id=connector.id,
        credential_id=credential.id,
        status=status,
        access_type=AccessType.PUBLIC,
        last_successful_index_time=last_successful_index_time,
    )
    db_session.add(cc_pair)
    db_session.commit()
    db_session.refresh(cc_pair)
    return cc_pair


def create_test_search_settings(db_session: Session, index_name: str) -> SearchSettings:
    """Create test search settings with all required fields."""
    search_settings = SearchSettings(
        model_name="test-model",
        model_dim=768,
        normalize=True,
        query_prefix="",
        passage_prefix="",
        status=IndexModelStatus.PRESENT,
        index_name=index_name,
    )
    db_session.add(search_settings)
    db_session.commit()
    db_session.refresh(search_settings)
    return search_settings
