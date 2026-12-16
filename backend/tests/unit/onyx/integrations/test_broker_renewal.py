from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pydantic import SecretStr
from sqlalchemy.orm import Session

from onyx.db.enums import (
    IntegrationAuthMethod,
    IntegrationAuthMode,
    IntegrationConnectionStatus,
    IntegrationKind,
)
from onyx.db.models import Integration, IntegrationConnection
from onyx.integrations import broker_client, broker_flow, call_credentials, connections
from onyx.integrations.connection_models import (
    ConnectionSecret,
    read_connection,
    secret_fingerprint,
)
from onyx.integrations.models import CallCredentials, McpServerConfig
from onyx.utils.sensitive import SensitiveValue

URLS = frozenset(
    p.url for p in broker_flow.CATALOG["google_workspace"].products if p.key == "gmail"
)
CLIENT = broker_client.BrokerClient(
    tenant_id="test",
    origin="https://site.example.org",
    key=Ed25519PrivateKey.generate(),
)
GRANT = "g" * 43


def _secret(grant: str = GRANT) -> ConnectionSecret:
    return ConnectionSecret(
        access_token="old",
        token_type="Bearer",
        broker_grant_id=grant,
        broker_credential="v1.old",
        broker_binding=connections.broker_binding(CLIENT, URLS),
    )


def _row(grant: str = GRANT) -> IntegrationConnection:
    return IntegrationConnection(
        id=5,
        integration_id=3,
        user_id=uuid4(),
        status=IntegrationConnectionStatus.CONNECTED,
        secret=SensitiveValue(
            encrypted_bytes=_secret(grant).model_dump_json().encode(),
            decrypt_fn=bytes.decode,
            is_json=True,
        ),
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
    )


@pytest.fixture
def site(monkeypatch: pytest.MonkeyPatch) -> Integration:
    monkeypatch.setattr(broker_flow, "for_integration", lambda *_: CLIENT)
    monkeypatch.setattr(broker_flow, "urls", lambda *_: URLS)
    return Integration(
        id=3,
        name="Google Workspace",
        kind=IntegrationKind.MCP,
        auth_method=IntegrationAuthMethod.OAUTH2,
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
    )


@pytest.mark.parametrize("replaced", [False, True])
def test_broker_renewal(
    site: Integration, monkeypatch: pytest.MonkeyPatch, replaced: bool
) -> None:
    row = _row()
    db = MagicMock(spec=Session)
    monkeypatch.setattr(
        connections,
        "get_connection_by_id",
        lambda *_, **__: _row("n" * 43) if replaced else row,
    )
    scopes = broker_flow.selection(URLS)[1]
    refresh = MagicMock(
        return_value=broker_client.BrokerGrant(
            grant_id=GRANT,
            credential=SecretStr("v1.rotated"),
            access_token=SecretStr("new"),
            expires_at=int(datetime.now(timezone.utc).timestamp()) + 3600,
            scopes=tuple(scopes | {"openid"}),
        )
    )
    monkeypatch.setattr(broker_client, "refresh", refresh)
    save = MagicMock()
    monkeypatch.setattr(connections, "update_connection_secret__no_commit", save)
    connections._refresh_connection(row, read_connection(row), site, db)
    refresh.assert_called_once_with(CLIENT, GRANT, credential="v1.old", scopes=scopes)
    if replaced:
        save.assert_not_called()
        db.commit.assert_not_called()
    else:
        assert (
            save.call_args.kwargs["secret"]
            == _secret()
            .model_copy(
                update={"access_token": "new", "broker_credential": "v1.rotated"}
            )
            .model_dump()
        )
        db.commit.assert_called_once()


@pytest.mark.parametrize(
    "error",
    [
        broker_client.PaidAccessRequired,
        broker_client.BrokerRejected,
        broker_client.BrokerUnavailable,
    ],
)
def test_broker_denial(
    site: Integration, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    row = _row()
    db = MagicMock(spec=Session)
    monkeypatch.setattr(connections, "get_connection_by_id", lambda *_, **__: row)
    monkeypatch.setattr(broker_client, "refresh", MagicMock(side_effect=error))
    connections._refresh_connection(row, read_connection(row), site, db)
    if error is broker_client.BrokerUnavailable:
        db.commit.assert_not_called()
        assert row.status is IntegrationConnectionStatus.CONNECTED
    else:
        db.commit.assert_called_once()
        assert row.status is IntegrationConnectionStatus.NEEDS_RECONNECT


def test_cached_token_bound_to_site(
    site: Integration, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _row()
    db = MagicMock(spec=Session)
    missing = connections.ConnectionProblem(
        code=connections.ConnectionState.NOT_CONNECTED, reason="missing"
    )
    assert isinstance(
        connections._connection_or_problem(site, row, missing, db, True),
        connections.ResolvedConnection,
    )
    monkeypatch.setattr(
        broker_flow, "urls", lambda *_: frozenset({"https://other.example.org"})
    )
    assert isinstance(
        connections._connection_or_problem(site, row, missing, db, True),
        connections.ConnectionProblem,
    )
    monkeypatch.setattr(broker_flow, "urls", lambda *_: URLS)
    monkeypatch.setattr(
        broker_flow,
        "for_integration",
        lambda *_: CLIENT.model_copy(update={"origin": "https://moved.example.org"}),
    )
    assert isinstance(
        connections._connection_or_problem(site, row, missing, db, True),
        connections.ConnectionProblem,
    )
    monkeypatch.setattr(
        broker_flow,
        "for_integration",
        lambda *_: CLIENT.model_copy(update={"tenant_id": "different"}),
    )
    assert isinstance(
        connections._connection_or_problem(site, row, missing, db, True),
        connections.ConnectionProblem,
    )


def test_401_expires_only_current_bearer(
    site: Integration, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _row()
    db = MagicMock(spec=Session)
    credentials = CallCredentials(
        integration_id=site.id,
        connection_id=row.id,
        connection_user_id=row.user_id,
        auth_method=site.auth_method,
        headers={},
        broker_managed=True,
        secret_fingerprint=secret_fingerprint(_secret()),
    )
    monkeypatch.setattr(
        call_credentials, "get_session_with_current_tenant", lambda: nullcontext(db)
    )
    monkeypatch.setattr(call_credentials, "get_connection_by_id", lambda *_, **__: row)
    monkeypatch.setattr(
        call_credentials, "get_oauth_client", MagicMock(side_effect=AssertionError)
    )
    assert (
        call_credentials.mcp_oauth_server(
            site, credentials, McpServerConfig(endpoints=()), db
        )
        is None
    )
    assert not call_credentials.mark_credential_rejected(
        credentials, rejected_token_fingerprint="stale"
    )
    db.commit.assert_not_called()
    assert not call_credentials.mark_credential_rejected(credentials)
    db.commit.assert_called_once()
    assert row.status is IntegrationConnectionStatus.CONNECTED
    assert connections._needs_refresh(read_connection(row), datetime.now(timezone.utc))
