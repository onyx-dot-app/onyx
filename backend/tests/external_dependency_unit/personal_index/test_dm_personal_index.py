"""Personal index data model: constraints, partial unique indexes and the
read-only helpers of onyx.db.personal_index. Every row is flushed, never
committed, and the test rolls it back."""

from collections.abc import Generator
from dataclasses import dataclass
from uuid import uuid4

import pytest
from sqlalchemy import delete, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from onyx.configs.constants import DocumentSource
from onyx.connectors.models import InputType
from onyx.db.enums import (
    AccessType,
    AccountType,
    CCPairRole,
    ConnectorCredentialPairStatus,
    IntegrationAuthMethod,
    IntegrationAuthMode,
    IntegrationConnectionStatus,
    IntegrationKind,
    PairingMode,
)
from onyx.db.models import (
    Connector,
    ConnectorCredentialPair,
    Credential,
    Integration,
    IntegrationConnection,
    User,
)
from onyx.db.personal_index import (
    get_content_pair,
    get_template_user_pairs,
    get_user_pair,
    get_user_pairs_for_connection,
    is_template,
)


@dataclass
class Rows:
    integration: Integration
    other_integration: Integration
    template: Connector
    alice: User
    bob: User
    alice_connection: IntegrationConnection
    bob_connection: IntegrationConnection


@pytest.fixture
def session(db_session: Session) -> Generator[Session, None, None]:
    db_session.rollback()
    try:
        yield db_session
    finally:
        db_session.rollback()


def _user(db_session: Session, prefix: str) -> User:
    user = User(
        id=uuid4(),
        email=f"{prefix}_{uuid4().hex[:8]}@example.com",
        hashed_password="unused",
        is_active=True,
        is_superuser=False,
        is_verified=True,
        account_type=AccountType.STANDARD,
    )
    db_session.add(user)
    db_session.flush()
    return user


def _integration(db_session: Session) -> Integration:
    integration = Integration(
        kind=IntegrationKind.MCP,
        name=f"pi-dm-{uuid4().hex[:8]}",
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.OAUTH2,
    )
    db_session.add(integration)
    db_session.flush()
    return integration


def _connection(
    db_session: Session, integration: Integration, user: User
) -> IntegrationConnection:
    connection = IntegrationConnection(
        integration_id=integration.id,
        user_id=user.id,
        secret={"access_token": "unused"},
        status=IntegrationConnectionStatus.CONNECTED,
    )
    db_session.add(connection)
    db_session.flush()
    return connection


def _connector(
    db_session: Session,
    *,
    pairing_mode: PairingMode = PairingMode.SINGLE,
    integration_id: int | None = None,
    search_time_check: bool = False,
) -> Connector:
    connector = Connector(
        name=f"pi-dm-{uuid4().hex[:8]}",
        source=DocumentSource.MOCK_CONNECTOR,
        input_type=InputType.LOAD_STATE,
        connector_specific_config={},
        pairing_mode=pairing_mode,
        integration_id=integration_id,
        search_time_check=search_time_check,
    )
    db_session.add(connector)
    db_session.flush()
    return connector


def _credential(
    db_session: Session,
    user: User | None,
    connection: IntegrationConnection | None,
) -> Credential:
    credential = Credential(
        source=DocumentSource.MOCK_CONNECTOR,
        credential_json=None,
        user_id=user.id if user else None,
        admin_public=False,
        integration_connection_id=connection.id if connection else None,
    )
    db_session.add(credential)
    db_session.flush()
    return credential


def _pair(
    db_session: Session,
    connector: Connector,
    credential: Credential,
    *,
    role: CCPairRole,
    creator: User | None,
    status: ConnectorCredentialPairStatus = ConnectorCredentialPairStatus.ACTIVE,
    access_type: AccessType = AccessType.PERSONAL,
) -> ConnectorCredentialPair:
    pair = ConnectorCredentialPair(
        connector_id=connector.id,
        credential_id=credential.id,
        name=f"pi-dm-{uuid4().hex[:8]}",
        status=status,
        access_type=access_type,
        role=role,
        creator_id=creator.id if creator else None,
    )
    db_session.add(pair)
    db_session.flush()
    return pair


def _user_pair(
    db_session: Session,
    connector: Connector,
    user: User,
    connection: IntegrationConnection | None,
    status: ConnectorCredentialPairStatus = ConnectorCredentialPairStatus.ACTIVE,
) -> ConnectorCredentialPair:
    credential = _credential(db_session, user, connection)
    return _pair(
        db_session,
        connector,
        credential,
        role=CCPairRole.USER,
        creator=user,
        status=status,
    )


def _flush_fails(db_session: Session, constraint: str, add: object) -> None:
    with pytest.raises(IntegrityError, match=constraint):
        with db_session.begin_nested():
            db_session.add(add)
            db_session.flush()


@pytest.fixture
def rows(session: Session) -> Rows:
    integration = _integration(session)
    alice = _user(session, "pi_dm_alice")
    bob = _user(session, "pi_dm_bob")
    return Rows(
        integration=integration,
        other_integration=_integration(session),
        template=_connector(
            session, pairing_mode=PairingMode.PER_USER, integration_id=integration.id
        ),
        alice=alice,
        bob=bob,
        alice_connection=_connection(session, integration, alice),
        bob_connection=_connection(session, integration, bob),
    )


def test_existing_rows_get_the_defaults(session: Session) -> None:
    """Rows written without the new columns (as every row before the
    migration) read as a single connector and a standard pair."""
    connector_id = session.execute(
        text(
            "INSERT INTO connector (name, source, input_type, "
            "connector_specific_config, kg_processing_enabled) "
            "VALUES ('pi-dm-raw', 'MOCK_CONNECTOR', 'LOAD_STATE', '{}', false) "
            "RETURNING id"
        )
    ).scalar_one()
    credential_id = session.execute(
        text(
            "INSERT INTO credential (source, admin_public) "
            "VALUES ('MOCK_CONNECTOR', true) RETURNING id"
        )
    ).scalar_one()
    session.execute(
        text(
            "INSERT INTO connector_credential_pair (id, name, status, "
            "connector_id, credential_id, access_type, total_docs_indexed) VALUES "
            "(nextval('connector_credential_pair_id_seq'), 'pi-dm-raw', 'ACTIVE', "
            ":connector_id, :credential_id, 'PUBLIC', 0)"
        ),
        {"connector_id": connector_id, "credential_id": credential_id},
    )

    connector = session.execute(
        text(
            "SELECT pairing_mode, integration_id, connect_enabled, connect_public, "
            "search_time_check, relist_freq, deleting_at FROM connector WHERE id = :id"
        ),
        {"id": connector_id},
    ).one()
    assert tuple(connector) == ("SINGLE", None, False, False, False, None, None)
    assert (
        session.execute(
            text("SELECT integration_connection_id FROM credential WHERE id = :id"),
            {"id": credential_id},
        ).scalar_one()
        is None
    )
    pair = session.execute(
        text(
            "SELECT role, hidden_from_chat FROM connector_credential_pair "
            "WHERE connector_id = :id"
        ),
        {"id": connector_id},
    ).one()
    assert tuple(pair) == ("STANDARD", False)


def test_template_needs_an_integration(session: Session) -> None:
    _flush_fails(
        session,
        "ck_connector_per_user_integration",
        Connector(
            name="pi-dm-no-integration",
            source=DocumentSource.MOCK_CONNECTOR,
            input_type=InputType.LOAD_STATE,
            connector_specific_config={},
            pairing_mode=PairingMode.PER_USER,
        ),
    )
    _flush_fails(
        session,
        "ck_connector_search_time_check_integration",
        Connector(
            name="pi-dm-no-integration",
            source=DocumentSource.MOCK_CONNECTOR,
            input_type=InputType.LOAD_STATE,
            connector_specific_config={},
            search_time_check=True,
        ),
    )


def test_user_and_content_pairs_must_be_personal(session: Session, rows: Rows) -> None:
    for role in (CCPairRole.USER, CCPairRole.CONTENT):
        credential = _credential(session, rows.alice, None)
        _flush_fails(
            session,
            "ck_cc_pair_role_personal",
            ConnectorCredentialPair(
                connector_id=rows.template.id,
                credential_id=credential.id,
                name="pi-dm-private",
                status=ConnectorCredentialPairStatus.ACTIVE,
                access_type=AccessType.PRIVATE,
                role=role,
                creator_id=rows.alice.id,
            ),
        )


def test_one_live_user_pair_per_template_and_user(session: Session, rows: Rows) -> None:
    first = _user_pair(session, rows.template, rows.alice, rows.alice_connection)
    second_credential = _credential(session, rows.alice, rows.alice_connection)
    second = ConnectorCredentialPair(
        connector_id=rows.template.id,
        credential_id=second_credential.id,
        name="pi-dm-second",
        status=ConnectorCredentialPairStatus.ACTIVE,
        access_type=AccessType.PERSONAL,
        role=CCPairRole.USER,
        creator_id=rows.alice.id,
    )
    _flush_fails(session, "uq_cc_pair_user_per_connector", second)

    # Another user on the same template is fine.
    _user_pair(session, rows.template, rows.bob, rows.bob_connection)

    # The old pair in DELETING does not block a new one.
    first.status = ConnectorCredentialPairStatus.DELETING
    session.flush()
    _user_pair(session, rows.template, rows.alice, rows.alice_connection)


def test_one_live_user_pair_per_credential(session: Session, rows: Rows) -> None:
    pair = _user_pair(session, rows.template, rows.alice, rows.alice_connection)
    other_template = _connector(
        session,
        pairing_mode=PairingMode.PER_USER,
        integration_id=rows.integration.id,
    )
    _flush_fails(
        session,
        "uq_cc_pair_user_credential",
        ConnectorCredentialPair(
            connector_id=other_template.id,
            credential_id=pair.credential_id,
            name="pi-dm-shared-credential",
            status=ConnectorCredentialPairStatus.ACTIVE,
            access_type=AccessType.PERSONAL,
            role=CCPairRole.USER,
            creator_id=rows.alice.id,
        ),
    )


def test_one_live_content_pair_per_template(session: Session, rows: Rows) -> None:
    first = _pair(
        session,
        rows.template,
        _credential(session, None, None),
        role=CCPairRole.CONTENT,
        creator=None,
    )
    _flush_fails(
        session,
        "uq_cc_pair_content_per_connector",
        ConnectorCredentialPair(
            connector_id=rows.template.id,
            credential_id=_credential(session, None, None).id,
            name="pi-dm-second-content",
            status=ConnectorCredentialPairStatus.ACTIVE,
            access_type=AccessType.PERSONAL,
            role=CCPairRole.CONTENT,
            creator_id=None,
        ),
    )
    first.status = ConnectorCredentialPairStatus.DELETING
    session.flush()
    second = _pair(
        session,
        rows.template,
        _credential(session, None, None),
        role=CCPairRole.CONTENT,
        creator=None,
    )
    assert get_content_pair(session, rows.template.id) == second


def test_deleted_connection_unlinks_the_credential(
    session: Session, rows: Rows
) -> None:
    pair = _user_pair(session, rows.template, rows.alice, rows.alice_connection)
    session.execute(
        delete(IntegrationConnection).where(
            IntegrationConnection.id == rows.alice_connection.id
        )
    )
    session.expire_all()
    assert pair.credential.integration_connection_id is None
    assert get_user_pair(session, rows.template.id, rows.alice.id) == pair


def test_integration_of_a_template_cannot_be_deleted(
    session: Session, rows: Rows
) -> None:
    with pytest.raises(IntegrityError, match="connector_integration_id_fkey"):
        with session.begin_nested():
            session.execute(
                delete(Integration).where(Integration.id == rows.integration.id)
            )


def test_helpers(session: Session, rows: Rows) -> None:
    single = _connector(session)
    assert is_template(rows.template)
    assert not is_template(single)

    alice_pair = _user_pair(session, rows.template, rows.alice, rows.alice_connection)
    bob_old = _user_pair(
        session,
        rows.template,
        rows.bob,
        rows.bob_connection,
        status=ConnectorCredentialPairStatus.DELETING,
    )
    bob_pair = _user_pair(session, rows.template, rows.bob, rows.bob_connection)
    content = _pair(
        session,
        rows.template,
        _credential(session, None, None),
        role=CCPairRole.CONTENT,
        creator=None,
    )

    assert get_template_user_pairs(session, rows.template.id) == [
        alice_pair,
        bob_pair,
    ]
    assert get_template_user_pairs(
        session, rows.template.id, include_deleting=True
    ) == [alice_pair, bob_old, bob_pair]
    assert get_template_user_pairs(session, single.id) == []

    assert get_user_pair(session, rows.template.id, rows.alice.id) == alice_pair
    assert get_user_pair(session, rows.template.id, rows.bob.id) == bob_pair
    assert get_user_pair(session, single.id, rows.alice.id) is None

    assert get_content_pair(session, rows.template.id) == content
    assert get_content_pair(session, single.id) is None

    # A second template on the same integration. Alice's pair there lost its
    # link (the connection row was deleted and the link set to NULL).
    other_template = _connector(
        session,
        pairing_mode=PairingMode.PER_USER,
        integration_id=rows.integration.id,
    )
    alice_unlinked = _user_pair(session, other_template, rows.alice, None)
    # A template on another integration, and a hand-made PERSONAL pair: neither
    # reads Alice's connection on this integration.
    third_template = _connector(
        session,
        pairing_mode=PairingMode.PER_USER,
        integration_id=rows.other_integration.id,
    )
    _user_pair(session, third_template, rows.alice, None)
    _pair(
        session,
        single,
        _credential(session, rows.alice, None),
        role=CCPairRole.STANDARD,
        creator=rows.alice,
    )

    assert get_user_pairs_for_connection(
        session, rows.integration.id, rows.alice.id
    ) == [alice_pair, alice_unlinked]
    assert get_user_pairs_for_connection(session, rows.integration.id, rows.bob.id) == [
        bob_pair
    ]
    assert (
        get_user_pairs_for_connection(session, rows.other_integration.id, rows.bob.id)
        == []
    )
