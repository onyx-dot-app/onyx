import json
import secrets
import time
from itertools import combinations
from uuid import uuid4

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from onyx.auth.pkce import compute_s256_challenge
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations import broker_client as api
from onyx.integrations import broker_flow as flow
from onyx.oauth.authorization_attempt import AuthorizationAttemptStore
from tests.unit.fakes import FakeCache


@pytest.fixture
def site(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[api.BrokerClient, flow.Connection, list[dict[str, str]]]:
    cache = FakeCache()
    monkeypatch.setattr(
        flow,
        "_ATTEMPTS",
        AuthorizationAttemptStore(
            cache_backend_provider=lambda: cache,
            namespace="broker",
            payload_type=flow._Pending,
        ),
    )
    records: list[dict[str, str]] = []
    key = Ed25519PrivateKey.generate()
    connection = flow.Connection(
        user_id=uuid4(),
        session_id="test-session",
        integration_id=23,
        configuration_fingerprint="config",
        server_urls=frozenset(["https://docsmcp.googleapis.com/mcp/v1"]),
    )

    def post(request: httpx.Request) -> httpx.Response:
        payload = jwt.decode(
            request.content,
            key.public_key(),
            algorithms=["EdDSA"],
            audience=str(request.url),
            issuer="paid",
        )["payload"]
        records.append(payload)
        if request.url.path == "/v1/start":
            return httpx.Response(
                200, json={"url": "https://oauth.onyx.app/connect/" + "a" * 43}
            )
        if request.url.path in ("/v1/activate", "/v1/release"):
            return httpx.Response(204)
        return httpx.Response(
            200,
            json={
                "access_token": "private",
                "grant_id": "g" * 43,
                "credential": "v1.private",
                "expires_at": int(time.time()) + 3600,
                "scopes": ["openid", "https://www.googleapis.com/auth/documents"],
            },
        )

    return (
        api.BrokerClient(
            tenant_id="paid",
            origin="https://site.example.org",
            key=key,
            transport=httpx.MockTransport(post),
        ),
        connection,
        records,
    )


def test_grant_lifecycle(
    site: tuple[api.BrokerClient, flow.Connection, list[dict[str, str]]],
) -> None:
    client, connection, calls = site
    assert flow.begin(client, connection, state=secrets.token_urlsafe(32)).startswith(
        "https://oauth.onyx.app/connect/"
    )
    state = calls[0]["state"]
    with pytest.raises(OnyxError):
        flow.complete(
            client,
            connection.model_copy(update={"session_id": "other"}),
            state=state,
            ticket="fake",
        )
    grant = flow.complete(client, connection, state=state, ticket="ticket")
    assert grant
    assert calls[0]["challenge"] == compute_s256_challenge(calls[1]["verifier"])
    assert "private" not in repr(grant) + grant.model_dump_json()
    assert "test-session" not in connection.model_dump_json()
    assert json.loads(client.model_dump_json()) == {
        "tenant_id": "paid",
        "origin": "https://site.example.org",
    }
    with pytest.raises(OnyxError):
        flow.complete(client, connection, state=state, ticket="again")
    api.activate(client, grant.grant_id)
    _, scopes = flow.selection(connection.server_urls)
    assert (
        api.refresh(
            client,
            grant.grant_id,
            credential=grant.credential.get_secret_value(),
            scopes=scopes,
        ).access_token.get_secret_value()
        == "private"
    )
    assert calls[-1]["credential"] == "v1.private"
    api.release(client, grant.grant_id)
    assert "credential" not in calls[-1]


def test_stale_attempt_and_cancel(
    site: tuple[api.BrokerClient, flow.Connection, list[dict[str, str]]],
) -> None:
    client, connection, calls = site
    flow.begin(client, connection, state=secrets.token_urlsafe(32))
    with pytest.raises(api.BrokerRejected):
        flow.complete(
            client,
            connection.model_copy(update={"integration_id": 2}),
            state=calls[0]["state"],
            ticket="t",
        )
    flow.begin(client, connection, state=secrets.token_urlsafe(32))
    assert (
        flow.complete(client, connection, state=calls[1]["state"], ticket=None) is None
    )
    assert len(calls) == 2
    flow.begin(client, connection, state=secrets.token_urlsafe(32))
    moved = client.model_copy(update={"origin": "https://moved.example.org"})
    with pytest.raises(api.BrokerRejected):
        flow.complete(moved, connection, state=calls[2]["state"], ticket="t")
    assert len(calls) == 3


def test_selection() -> None:
    for product in ("tasks", "other", "docs.evil"):
        with pytest.raises(api.BrokerRejected):
            flow.selection(frozenset([f"https://{product}mcp.googleapis.com/mcp/v1"]))
    names = ["gmail", "drive", "calendar", "docs", "sheets", "slides"]
    for n in range(1, 7):
        for group in combinations(names, n):
            keys, scopes = flow.selection(
                frozenset(f"https://{p}mcp.googleapis.com/mcp/v1" for p in group)
            )
            assert keys == set(group)
            assert (
                not {
                    "https://www.googleapis.com/auth/drive",
                    "https://www.googleapis.com/auth/tasks",
                }
                & scopes
            )
            assert len(scopes) == n + len(keys & {"gmail", "drive", "calendar"})


@pytest.mark.parametrize(
    "status,error",
    [
        (302, api.BrokerUnavailable),
        (401, api.BrokerRejected),
        (403, api.PaidAccessRequired),
        (503, api.BrokerUnavailable),
    ],
)
def test_errors(status: int, error: type[Exception]) -> None:
    client = api.BrokerClient(
        tenant_id="paid",
        origin="https://site.example.org",
        key=Ed25519PrivateKey.generate(),
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(
                status, headers={"location": "https://evil.example.org"}
            )
        ),
    )
    with pytest.raises(error):
        api.release(client, "g" * 43)


@pytest.mark.parametrize(
    "case",
    ["success", "other_session", "denied", "refused", "mixed", "settings_changed"],
)
def test_google_integration_callback(
    site: tuple[api.BrokerClient, flow.Connection, list[dict[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    from unittest.mock import MagicMock

    from onyx.db.enums import (
        IntegrationAuthMethod,
        IntegrationAuthMode,
        IntegrationKind,
    )
    from onyx.db.models import Integration, User
    from onyx.integrations import oauth

    client, connection, calls = site
    db = MagicMock()
    monkeypatch.setattr(
        flow, "fetch_ee_implementation_or_noop", lambda *_: lambda _: None
    )
    integration = Integration(
        id=connection.integration_id,
        kind=IntegrationKind.MCP,
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.OAUTH2,
        name="Docs",
    )
    user = User(id=connection.user_id)
    cache = FakeCache()
    monkeypatch.setattr(
        oauth,
        "INTEGRATION_OAUTH_ATTEMPTS",
        AuthorizationAttemptStore(
            cache_backend_provider=lambda: cache,
            namespace="integration",
            payload_type=oauth.IntegrationOAuthAttemptPayload,
        ),
    )
    monkeypatch.setattr(flow, "for_integration", lambda *_: client)
    monkeypatch.setattr(flow, "urls", lambda *_: connection.server_urls)
    monkeypatch.setattr(oauth, "_oauth_client_or_raise", MagicMock())
    monkeypatch.setattr(oauth, "oauth_client_configured", lambda *_: True)
    monkeypatch.setattr(oauth, "integration_catalog_entry", lambda *_: None)
    monkeypatch.setattr(oauth, "_configuration_fingerprint", lambda *_: "a" * 64)
    monkeypatch.setattr(oauth, "get_integration_by_id", lambda *_: integration)
    monkeypatch.setattr(oauth, "get_viewable_integration", lambda *_: integration)
    monkeypatch.setattr(oauth, "lock_integration__no_commit", MagicMock())
    monkeypatch.setattr(oauth, "set_member_on__no_commit", MagicMock())
    monkeypatch.setattr(oauth, "save_unloaded_mcp_actions__no_commit", MagicMock())
    save = MagicMock()
    save.return_value.id = 42
    monkeypatch.setattr(oauth, "upsert_connection__no_commit", save)
    confirm = MagicMock(side_effect=lambda _: db.commit.assert_called_once())
    monkeypatch.setattr(oauth.broker_lifecycle, "confirm", confirm)
    target = MagicMock()
    monkeypatch.setattr(oauth, "load_mcp_server_config", lambda *_: target)
    fetch = MagicMock()
    monkeypatch.setattr(oauth, "prepare_mcp_actions_fetch", fetch)
    url = oauth.start_integration_oauth(
        integration, user, db, session_id=connection.session_id
    )
    state = calls[0]["state"]
    assert url.endswith("?state=" + state)
    if case == "refused":
        fetch.return_value.side_effect = RuntimeError("provider unavailable")
    if case == "settings_changed":
        db.expire_all.side_effect = lambda: monkeypatch.setattr(
            oauth, "load_mcp_server_config", lambda *_: MagicMock()
        )

    def complete() -> oauth.IntegrationOAuthCallbackResult:
        return oauth.complete_integration_oauth(
            "code" if case == "mixed" else None,
            state,
            user,
            db,
            session_id="other" if case == "other_session" else connection.session_id,
            error="access_denied" if case == "denied" else None,
            ticket=None if case == "denied" else "z" * 43,
        )

    if case != "success":
        with pytest.raises(OnyxError):
            complete()
        save.assert_not_called()
        confirm.assert_not_called()
        if case not in ("refused", "settings_changed"):
            assert len(calls) == 1
        return
    assert complete().integration_id == integration.id
    assert fetch.call_args.kwargs["pending_google"] == (
        target,
        connection.server_urls,
        "private",
    )
    secret = save.call_args.kwargs["secret"]
    assert secret["broker_grant_id"] == "g" * 43
    assert secret["broker_credential"] == "v1.private"
    assert secret["refresh_token"] is None
    assert secret["access_token"] == "private"
    assert save.call_args.kwargs["user_id"] == user.id
    confirm.assert_called_once_with(42)
    with pytest.raises(OnyxError):
        complete()
