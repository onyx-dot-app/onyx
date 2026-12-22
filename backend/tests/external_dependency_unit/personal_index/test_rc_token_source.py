"""The personal index token source and the instantiate_connector wiring, on
Postgres and Redis. The token source opens its own sessions, so the rows are
committed and deleted at the end."""

from collections.abc import Generator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from onyx.configs.constants import DocumentSource
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    CredentialInvalidError,
)
from onyx.connectors.factory import instantiate_connector
from onyx.connectors.models import InputType
from onyx.connectors.personal_index.build import build_recheck_connector
from onyx.connectors.personal_index.models import AccessResult, DocumentAccessCheck
from onyx.connectors.personal_index.token_source import (
    ConnectionTokenSource,
    RejectedTokenKind,
    TokenRefreshPendingError,
    UserTokenSource,
    credential_connection_id,
    rejected_token_kind,
    report_rejected_token,
    user_connection_id,
    uses_integration_token,
)
from onyx.db.enums import IntegrationConnectionStatus
from onyx.db.models import (
    Connector,
    ConnectorCredentialPair,
    Credential,
    IntegrationConnection,
    User,
)
from onyx.integrations.connection_models import ConnectionSecret, RefreshedGrant
from onyx.integrations.connections import (
    _RefreshPermanentError,
    _RefreshTemporaryError,
)
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.personal_index.pi_fixtures import (
    MOCK_RECHECK_SOURCE,
    FakeRecheckConnector,
    connect_user,
    create_oauth_integration,
    create_template,
    create_user_connection,
    delete_integration_rows,
    fake_recheck_connector,
    user_token,
)

TENANT_ID = POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE


@dataclass
class Setup:
    integration_id: int
    template: Connector
    alice: User
    bob: User
    alice_connection: IntegrationConnection
    alice_pair: ConnectorCredentialPair
    bob_pair: ConnectorCredentialPair


@pytest.fixture
def setup(
    db_session: Session,
    make_test_user: MakeTestUser,
    tenant_context: None,  # noqa: ARG001
) -> Generator[Setup, None, None]:
    alice = make_test_user("pi_rc_alice")
    bob = make_test_user("pi_rc_bob")
    integration = create_oauth_integration(db_session)
    integration_id = integration.id
    try:
        alice_connection = create_user_connection(
            db_session,
            integration_id,
            alice.id,
            access_token=user_token(alice.email),
            refresh_token="alice-refresh",
        )
        template = create_template(db_session, integration_id)
        alice_pair = connect_user(db_session, template, alice.id, alice.email)
        # Bob has no connection: his credential is unlinked.
        bob_pair = connect_user(db_session, template, bob.id, bob.email)
        db_session.commit()
        yield Setup(
            integration_id=integration_id,
            template=template,
            alice=alice,
            bob=bob,
            alice_connection=alice_connection,
            alice_pair=alice_pair,
            bob_pair=bob_pair,
        )
    finally:
        db_session.rollback()
        delete_integration_rows(db_session, integration_id)


def test_connection_token_source_reads_the_connection(setup: Setup) -> None:
    source = ConnectionTokenSource(TENANT_ID, setup.alice_pair.credential_id)

    token = source.get_access_token()

    assert token.access_token == user_token(setup.alice.email)
    assert source.integration_id == setup.integration_id


def test_unlinked_credential_is_a_credential_error(setup: Setup) -> None:
    source = ConnectionTokenSource(TENANT_ID, setup.bob_pair.credential_id)

    with pytest.raises(CredentialExpiredError):
        source.get_access_token()
    # The integration still resolves through the template, so the budget key
    # stays the same after the connection is gone.
    assert source.integration_id == setup.integration_id


def test_deleted_connection_unlinks_and_fails(
    setup: Setup, db_session: Session
) -> None:
    db_session.execute(
        delete(IntegrationConnection).where(
            IntegrationConnection.id == setup.alice_connection.id
        )
    )
    db_session.commit()

    with pytest.raises(CredentialExpiredError):
        ConnectionTokenSource(
            TENANT_ID, setup.alice_pair.credential_id
        ).get_access_token()


def test_needs_reconnect_is_a_credential_error(
    setup: Setup, db_session: Session
) -> None:
    setup.alice_connection.status = IntegrationConnectionStatus.NEEDS_RECONNECT
    db_session.commit()

    with pytest.raises(CredentialExpiredError):
        ConnectionTokenSource(
            TENANT_ID, setup.alice_pair.credential_id
        ).get_access_token()
    with pytest.raises(CredentialExpiredError):
        UserTokenSource(
            TENANT_ID, setup.integration_id, setup.alice.id
        ).get_access_token()


def test_user_token_source(setup: Setup) -> None:
    assert UserTokenSource(
        TENANT_ID, setup.integration_id, setup.alice.id
    ).get_access_token().access_token == user_token(setup.alice.email)
    with pytest.raises(CredentialExpiredError):
        UserTokenSource(
            TENANT_ID, setup.integration_id, setup.bob.id
        ).get_access_token()


def test_expiring_token_refreshes_through_the_connection(
    setup: Setup, db_session: Session
) -> None:
    setup.alice_connection.expires_at = datetime.now(timezone.utc) - timedelta(
        minutes=1
    )
    db_session.commit()
    grant = RefreshedGrant(
        secret=ConnectionSecret(access_token="alice-refreshed"), expires_in=3600
    )

    with patch(
        "onyx.integrations.connections._request_refreshed_grant",
        return_value=grant,
    ) as refresh:
        token = ConnectionTokenSource(
            TENANT_ID, setup.alice_pair.credential_id
        ).get_access_token()

    assert refresh.call_count == 1
    assert token.access_token == "alice-refreshed"
    assert token.expires_at is not None
    assert token.expires_at > datetime.now(timezone.utc)
    # The refresh wrote the shared connection row, so every use reads it.
    db_session.expire_all()
    assert (
        UserTokenSource(TENANT_ID, setup.integration_id, setup.alice.id)
        .get_access_token()
        .access_token
        == "alice-refreshed"
    )


def test_expired_token_after_a_failed_refresh_is_a_credential_error(
    setup: Setup, db_session: Session
) -> None:
    """A temporary refresh failure keeps the old token in the row. The token
    source does not hand it to the connector."""
    setup.alice_connection.expires_at = datetime.now(timezone.utc) - timedelta(
        minutes=1
    )
    db_session.commit()

    with (
        patch(
            "onyx.integrations.connections._request_refreshed_grant",
            side_effect=_RefreshTemporaryError("503"),
        ),
        pytest.raises(CredentialExpiredError),
    ):
        ConnectionTokenSource(
            TENANT_ID, setup.alice_pair.credential_id
        ).get_access_token()


def _alice_status(setup: Setup, db_session: Session) -> IntegrationConnectionStatus:
    db_session.expire_all()
    connection = db_session.get_one(IntegrationConnection, setup.alice_connection.id)
    return connection.status


def test_a_refused_token_with_a_revoked_grant_needs_a_reconnect(
    setup: Setup, db_session: Session
) -> None:
    """The source refuses a token that has not expired (the user revoked
    the grant). The refresh is refused with invalid_grant, so the
    connection shows Reconnect and Connect starts a new sign-in."""
    with patch(
        "onyx.integrations.connections._request_refreshed_grant",
        side_effect=_RefreshPermanentError("invalid_grant"),
    ):
        report_rejected_token(
            TENANT_ID,
            RejectedTokenKind.EXPIRED,
            connection_id=setup.alice_connection.id,
        )

    assert (
        _alice_status(setup, db_session) is IntegrationConnectionStatus.NEEDS_RECONNECT
    )


def test_a_refused_token_with_a_short_refresh_error_stays_connected(
    setup: Setup, db_session: Session
) -> None:
    with patch(
        "onyx.integrations.connections._request_refreshed_grant",
        side_effect=_RefreshTemporaryError("503"),
    ):
        report_rejected_token(
            TENANT_ID,
            RejectedTokenKind.EXPIRED,
            connection_id=setup.alice_connection.id,
        )

    assert _alice_status(setup, db_session) is IntegrationConnectionStatus.CONNECTED


def test_a_missing_permission_needs_a_reconnect(
    setup: Setup, db_session: Session
) -> None:
    report_rejected_token(
        TENANT_ID,
        RejectedTokenKind.INVALID,
        connection_id=setup.alice_connection.id,
    )

    assert (
        _alice_status(setup, db_session) is IntegrationConnectionStatus.NEEDS_RECONNECT
    )


def test_connection_ids(setup: Setup) -> None:
    """A user pair's credential links the user's connection; Bob's credential
    is unlinked and Bob has no connection."""
    assert (
        credential_connection_id(TENANT_ID, setup.alice_pair.credential_id)
        == setup.alice_connection.id
    )
    assert credential_connection_id(TENANT_ID, setup.bob_pair.credential_id) is None
    assert (
        user_connection_id(TENANT_ID, setup.integration_id, setup.alice.id)
        == setup.alice_connection.id
    )
    assert user_connection_id(TENANT_ID, setup.integration_id, setup.bob.id) is None


def test_rejected_token_kind() -> None:
    assert rejected_token_kind(TokenRefreshPendingError("x")) is None
    assert rejected_token_kind(CredentialExpiredError("x")) is RejectedTokenKind.EXPIRED
    assert rejected_token_kind(CredentialInvalidError("x")) is RejectedTokenKind.INVALID
    assert rejected_token_kind(ValueError("x")) is None


def test_uses_integration_token(setup: Setup, db_session: Session) -> None:
    alice_credential = db_session.get_one(Credential, setup.alice_pair.credential_id)
    bob_credential = db_session.get_one(Credential, setup.bob_pair.credential_id)
    assert uses_integration_token(db_session, alice_credential)
    # Unlinked, but a user pair uses it.
    assert uses_integration_token(db_session, bob_credential)

    plain = Credential(
        source=MOCK_RECHECK_SOURCE, credential_json=None, admin_public=True
    )
    db_session.add(plain)
    db_session.flush()
    try:
        assert not uses_integration_token(db_session, plain)
    finally:
        db_session.rollback()


def test_instantiate_connector_sets_the_token_source(
    setup: Setup, db_session: Session
) -> None:
    alice_credential = db_session.get_one(Credential, setup.alice_pair.credential_id)
    with fake_recheck_connector() as fake:
        fake.set_access(
            user_token(setup.alice.email),
            {"doc-1": AccessResult.GRANTED, "doc-2": AccessResult.REVOKED},
        )
        connector = instantiate_connector(
            db_session,
            MOCK_RECHECK_SOURCE,
            InputType.POLL,
            setup.template.connector_specific_config,
            alice_credential,
        )
        assert isinstance(connector, fake)
        result = connector.check_document_access(
            [
                DocumentAccessCheck(document_id="doc-1"),
                DocumentAccessCheck(document_id="doc-2"),
                DocumentAccessCheck(document_id="doc-3"),
            ]
        )

    # doc-3 has no answer: the framework reads it as UNKNOWN.
    assert result == {"doc-1": AccessResult.GRANTED, "doc-2": AccessResult.REVOKED}


def test_instantiate_connector_refuses_a_source_without_the_mixin(
    setup: Setup, db_session: Session
) -> None:
    alice_credential = db_session.get_one(Credential, setup.alice_pair.credential_id)
    with pytest.raises(ConnectorValidationError):
        instantiate_connector(
            db_session,
            DocumentSource.WEB,
            InputType.LOAD_STATE,
            {"base_url": "https://example.com"},
            alice_credential,
        )


def test_build_recheck_connector_answers_per_user(setup: Setup) -> None:
    alice_token = user_token(setup.alice.email)
    with fake_recheck_connector() as fake:
        fake.set_access(alice_token, {"doc-1": AccessResult.REVOKED})
        fake.set_access(
            user_token(setup.bob.email),
            {"doc-1": AccessResult.GRANTED},
        )
        connector = build_recheck_connector(
            setup.template,
            ConnectionTokenSource(TENANT_ID, setup.alice_pair.credential_id),
        )
        result = connector.check_document_access(
            [DocumentAccessCheck(document_id="doc-1")]
        )
        calls = list(fake.calls)

    assert result == {"doc-1": AccessResult.REVOKED}
    assert calls == [(alice_token, "document", ["doc-1"])]
    assert isinstance(connector, FakeRecheckConnector)
    assert connector.token_source is not None
    assert (
        connector.source_api_budget_key(connector.token_source)
        == f"integration:{setup.integration_id}"
    )


def test_auth_error_raises_a_credential_error(setup: Setup) -> None:
    with fake_recheck_connector() as fake:
        fake.set_access(user_token(setup.alice.email), {}, auth_error=True)
        connector = build_recheck_connector(
            setup.template,
            ConnectionTokenSource(TENANT_ID, setup.alice_pair.credential_id),
        )
        with pytest.raises(CredentialExpiredError):
            connector.check_document_access([DocumentAccessCheck(document_id="d")])
