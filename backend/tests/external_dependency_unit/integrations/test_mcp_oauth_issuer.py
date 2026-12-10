"""MCP OAuth against a real local authorization server: the callback issuer
check (RFC 9207), the registration metadata, and authorization server changes.

The server runs two issuers on one port (``/as-a`` and ``/as-b``). Its
protected resource metadata names the active one."""

import asyncio
import socket
import threading
from collections.abc import Generator
from typing import Any, Literal
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlparse

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from mcp.shared.auth import OAuthClientInformationFull
from pydantic import AnyUrl, BaseModel, Field
from sqlalchemy.orm import Session

from onyx.db.enums import (
    IntegrationAuthMethod,
    IntegrationAuthMode,
    IntegrationConnectionStatus,
    IntegrationOAuthProviderMode,
    Permission,
)
from onyx.db.integration_connection import (
    get_connection,
    get_oauth_client,
    set_oauth_client_credentials__no_commit,
)
from onyx.db.models import Integration, User
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.connection_models import (
    OAUTH_CLIENT_INFO_KEY,
    OAUTH_METADATA_KEY,
    read_connection,
    read_oauth_client,
)
from onyx.integrations.oauth import start_integration_oauth
from onyx.server.features.integrations.connections_api import oauth_callback
from onyx.server.features.integrations.models import IntegrationOAuthCallbackRequest
from onyx.server.features.mcp.client_metadata import (
    mcp_oauth_redirect_uri,
)
from onyx.server.features.mcp.oauth import (
    IntegrationTokenStorage,
    MCPClientRegistrationConflict,
)
from onyx.server.security.models import SSRFProtectionLevel, outbound_ssrf_params
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.integration_helpers import make_mcp_integration
from tests.external_dependency_unit.integrations.conftest import new_oauth_client

CallbackIss = Literal["correct", "missing", "other"]
CIMD_WEB_DOMAIN = "https://onyx.example.test"


class FakeAuthorizationServer(BaseModel):
    base_url: str
    active: str = "as-a"
    iss_supported: bool = True
    callback_iss: CallbackIss = "correct"
    callback_error: str | None = None
    metadata_status: int = 200
    registrations: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    authorize_queries: dict[str, list[dict[str, str]]] = Field(default_factory=dict)
    token_forms: dict[str, list[dict[str, str]]] = Field(default_factory=dict)

    def issuer(self, name: str) -> str:
        return f"{self.base_url}/{name}"

    def reset(self) -> None:
        for name, value in FakeAuthorizationServer(base_url=self.base_url):
            if name != "base_url":
                setattr(self, name, value)


def _app(server: FakeAuthorizationServer) -> FastAPI:
    app = FastAPI()
    resource_metadata = f"{server.base_url}/.well-known/oauth-protected-resource/mcp"

    @app.api_route("/mcp", methods=["GET", "POST"])
    def mcp() -> Response:
        return Response(
            status_code=401,
            headers={
                "WWW-Authenticate": f'Bearer resource_metadata="{resource_metadata}"'
            },
        )

    @app.get("/.well-known/oauth-protected-resource/mcp")
    def protected_resource() -> dict[str, Any]:
        return {
            "resource": f"{server.base_url}/mcp",
            "authorization_servers": [server.issuer(server.active)],
        }

    @app.get("/.well-known/oauth-authorization-server/{name}")
    def metadata(name: str) -> Any:
        if server.metadata_status != 200:
            return Response(status_code=server.metadata_status)
        issuer = server.issuer(name)
        return {
            "issuer": issuer,
            "authorization_endpoint": f"{issuer}/authorize",
            "token_endpoint": f"{issuer}/token",
            "registration_endpoint": f"{issuer}/register",
            "response_types_supported": ["code"],
            "code_challenge_methods_supported": ["S256"],
            "authorization_response_iss_parameter_supported": server.iss_supported,
        }

    @app.post("/{name}/register")
    async def register(name: str, request: Request) -> JSONResponse:
        body = await request.json()
        registered = server.registrations.setdefault(name, [])
        registered.append(body)
        return JSONResponse(
            {**body, "client_id": f"{name}-client-{len(registered)}"},
            status_code=201,
        )

    @app.get("/{name}/authorize")
    def authorize(name: str, request: Request) -> RedirectResponse:
        query = dict(request.query_params)
        server.authorize_queries.setdefault(name, []).append(query)
        params = {"state": query["state"]}
        if server.callback_error:
            params["error"] = server.callback_error
            params["error_description"] = "Provider text"
        else:
            params["code"] = f"{name}-code"
        if server.callback_iss == "correct":
            params["iss"] = server.issuer(name)
        elif server.callback_iss == "other":
            params["iss"] = f"{server.base_url}/attacker"
        return RedirectResponse(f"{query['redirect_uri']}?{urlencode(params)}")

    @app.post("/{name}/token")
    async def token(name: str, request: Request) -> dict[str, Any]:
        form = await request.form()
        server.token_forms.setdefault(name, []).append(
            {key: str(value) for key, value in form.items()}
        )
        return {
            "access_token": f"{name}-access",
            "refresh_token": f"{name}-refresh",
            "token_type": "Bearer",
            "expires_in": 3600,
        }

    return app


@pytest.fixture(scope="module")
def _running_server() -> Generator[FakeAuthorizationServer, None, None]:
    # The socket listens before the thread starts, so no wait is needed.
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    server = FakeAuthorizationServer(
        base_url=f"http://127.0.0.1:{sock.getsockname()[1]}"
    )
    uvicorn_server = uvicorn.Server(uvicorn.Config(_app(server), log_level="warning"))
    thread = threading.Thread(
        target=uvicorn_server.run, kwargs={"sockets": [sock]}, daemon=True
    )
    thread.start()
    try:
        yield server
    finally:
        uvicorn_server.should_exit = True
        thread.join(timeout=10)
        sock.close()


@pytest.fixture
def auth_server(
    _running_server: FakeAuthorizationServer,
) -> Generator[FakeAuthorizationServer, None, None]:
    _running_server.reset()
    # The server is on loopback, which the default SSRF level blocks.
    with patch(
        "onyx.server.features.mcp.ssrf._mcp_ssrf_params",
        lambda: outbound_ssrf_params(SSRFProtectionLevel.DISABLED),
    ):
        yield _running_server


def _integration(
    db_session: Session,
    server: FakeAuthorizationServer,
    *,
    auth_mode: IntegrationAuthMode = IntegrationAuthMode.INDIVIDUAL,
    client_id: str | None = None,
    client_secret: str | None = None,
    registration: dict[str, Any] | None = None,
    cimd_enabled: bool = False,
) -> Integration:
    oauth_client = new_oauth_client(
        IntegrationOAuthProviderMode.DISCOVERY,
        client_id=client_id,
        client_secret=client_secret,
        registration=registration,
    )
    oauth_client.cimd_enabled = cimd_enabled
    return make_mcp_integration(
        db_session,
        server_url=f"{server.base_url}/mcp",
        auth_mode=auth_mode,
        auth_method=IntegrationAuthMethod.OAUTH2,
        oauth_client=oauth_client,
    )[0]


def _authorize(authorization_url: str) -> dict[str, str]:
    """Follows the authorization URL to the redirect and returns its query."""
    response = httpx.get(authorization_url, follow_redirects=False)
    assert response.status_code in (302, 307)
    location = urlparse(response.headers["location"])
    assert f"{location.scheme}://{location.netloc}{location.path}" == (
        mcp_oauth_redirect_uri()
    )
    return {key: values[0] for key, values in parse_qs(location.query).items()}


def _callback(user: User, db_session: Session, params: dict[str, str]) -> None:
    request = Request({"type": "http"})
    request.state.token_scopes = [Permission.MANAGE_ACTIONS]
    oauth_callback(
        request,
        IntegrationOAuthCallbackRequest.model_validate(params),
        user,
        db_session,
    )


def _sign_in(
    integration: Integration, user: User, db_session: Session
) -> dict[str, str]:
    authorization_url = start_integration_oauth(integration, user, db_session)
    params = _authorize(authorization_url)
    _callback(user, db_session, params)
    return params


@pytest.mark.parametrize("web_domain", ["http://localhost:3000", CIMD_WEB_DOMAIN])
def test_sign_in_with_the_recorded_issuer_registers_and_completes(
    db_session: Session,
    make_test_user: MakeTestUser,
    auth_server: FakeAuthorizationServer,
    web_domain: str,
) -> None:
    with patch("onyx.server.features.mcp.client_metadata.WEB_DOMAIN", web_domain):
        integration = _integration(db_session, auth_server)
        user = make_test_user("mcp_iss_ok")
        params = _sign_in(integration, user, db_session)

    assert params["iss"] == auth_server.issuer("as-a")
    [registration] = auth_server.registrations["as-a"]
    assert registration["application_type"] == "web"
    assert registration["redirect_uris"] == [f"{web_domain}/mcp/oauth/callback"]
    [token_form] = auth_server.token_forms["as-a"]
    assert token_form["code"] == "as-a-code"
    connection = get_connection(db_session, integration.id, user.id)
    assert connection is not None
    assert read_connection(connection).secret.access_token == "as-a-access"


@pytest.mark.parametrize(
    ("iss_supported", "callback_iss", "oauth_error"),
    [
        (True, "other", "issuer_mismatch"),
        (False, "other", "issuer_mismatch"),
        (True, "missing", "issuer_missing"),
    ],
)
def test_callback_with_a_wrong_or_missing_issuer_is_rejected_before_the_exchange(
    db_session: Session,
    make_test_user: MakeTestUser,
    auth_server: FakeAuthorizationServer,
    iss_supported: bool,
    callback_iss: CallbackIss,
    oauth_error: str,
) -> None:
    auth_server.iss_supported = iss_supported
    auth_server.callback_iss = callback_iss
    integration = _integration(db_session, auth_server)
    user = make_test_user("mcp_iss_rejected")
    params = _authorize(start_integration_oauth(integration, user, db_session))

    with pytest.raises(OnyxError) as error:
        _callback(user, db_session, params)

    assert error.value.extra == {"oauth_error": oauth_error}
    assert "as-a" not in auth_server.token_forms
    assert get_connection(db_session, integration.id, user.id) is None
    # The rejected response used up the attempt.
    auth_server.callback_iss = "correct"
    with pytest.raises(OnyxError) as replay:
        _callback(user, db_session, {**params, "iss": auth_server.issuer("as-a")})
    assert replay.value.extra != {"oauth_error": oauth_error}
    assert "as-a" not in auth_server.token_forms


def test_missing_issuer_is_accepted_when_the_server_does_not_advertise_it(
    db_session: Session,
    make_test_user: MakeTestUser,
    auth_server: FakeAuthorizationServer,
) -> None:
    auth_server.iss_supported = False
    auth_server.callback_iss = "missing"
    integration = _integration(db_session, auth_server)
    user = make_test_user("mcp_iss_legacy")

    params = _sign_in(integration, user, db_session)

    assert "iss" not in params
    assert get_connection(db_session, integration.id, user.id) is not None


@pytest.mark.parametrize("callback_iss", ["correct", "other"])
def test_provider_error_text_is_shown_only_after_the_issuer_check(
    db_session: Session,
    make_test_user: MakeTestUser,
    auth_server: FakeAuthorizationServer,
    callback_iss: CallbackIss,
) -> None:
    auth_server.callback_error = "access_denied"
    auth_server.callback_iss = callback_iss
    integration = _integration(db_session, auth_server)
    user = make_test_user("mcp_iss_provider_error")
    params = _authorize(start_integration_oauth(integration, user, db_session))

    with pytest.raises(OnyxError) as error:
        _callback(user, db_session, params)

    if callback_iss == "correct":
        assert error.value.detail == "Provider text"
        assert error.value.extra == {"oauth_error": "access_denied"}
    else:
        assert "Provider text" not in error.value.detail
        assert error.value.extra == {"oauth_error": "issuer_mismatch"}
    assert get_connection(db_session, integration.id, user.id) is None


def test_shared_registration_moves_to_a_new_authorization_server(
    db_session: Session,
    make_test_user: MakeTestUser,
    auth_server: FakeAuthorizationServer,
) -> None:
    integration = _integration(db_session, auth_server)
    first = make_test_user("mcp_iss_first")
    second = make_test_user("mcp_iss_second")
    _sign_in(integration, first, db_session)
    [old_registration] = auth_server.registrations["as-a"]

    auth_server.active = "as-b"
    params = _sign_in(integration, second, db_session)

    assert params["iss"] == auth_server.issuer("as-b")
    [authorize_query] = auth_server.authorize_queries["as-b"]
    assert authorize_query["client_id"] == "as-b-client-1"
    assert len(auth_server.registrations["as-b"]) == 1
    assert (
        old_registration["client_name"]
        == (auth_server.registrations["as-b"][0]["client_name"])
    )
    db_session.expire_all()
    oauth_client = get_oauth_client(db_session, integration.id)
    assert oauth_client is not None
    stored = read_oauth_client(oauth_client)
    assert stored.client_id == "as-b-client-1"
    assert stored.registration[OAUTH_CLIENT_INFO_KEY]["issuer"] == (
        auth_server.issuer("as-b")
    )
    first_connection = get_connection(db_session, integration.id, first.id)
    assert first_connection is not None
    assert first_connection.status is IntegrationConnectionStatus.NEEDS_RECONNECT
    second_connection = get_connection(db_session, integration.id, second.id)
    assert second_connection is not None
    assert second_connection.status is IntegrationConnectionStatus.CONNECTED


def test_metadata_stored_by_one_sign_in_does_not_break_a_pending_one(
    db_session: Session,
    make_test_user: MakeTestUser,
    auth_server: FakeAuthorizationServer,
) -> None:
    """The first completed sign-in stores the metadata, which binds an
    unstamped client to its issuer. A sign-in that started before must
    still complete."""
    integration = _integration(
        db_session, auth_server, client_id="entered-client", client_secret="s"
    )
    first = make_test_user("mcp_iss_pending_first")
    second = make_test_user("mcp_iss_pending_second")
    first_params = _authorize(start_integration_oauth(integration, first, db_session))
    second_params = _authorize(start_integration_oauth(integration, second, db_session))

    _callback(first, db_session, first_params)
    _callback(second, db_session, second_params)

    assert get_connection(db_session, integration.id, second.id) is not None


def test_a_sign_in_pending_at_an_old_server_is_rejected_before_the_exchange(
    db_session: Session,
    make_test_user: MakeTestUser,
    auth_server: FakeAuthorizationServer,
) -> None:
    """A sign-in started at as-a must not complete after the client moved to
    as-b: the code and the client never go to as-a's token endpoint."""
    integration = _integration(db_session, auth_server)
    first = make_test_user("mcp_iss_race_first")
    pending = make_test_user("mcp_iss_race_pending")
    moved = make_test_user("mcp_iss_race_moved")
    _sign_in(integration, first, db_session)
    pending_params = _authorize(
        start_integration_oauth(integration, pending, db_session)
    )
    auth_server.active = "as-b"
    _sign_in(integration, moved, db_session)

    with pytest.raises(OnyxError):
        _callback(pending, db_session, pending_params)

    assert len(auth_server.token_forms["as-a"]) == 1
    db_session.expire_all()
    assert get_connection(db_session, integration.id, pending.id) is None
    moved_connection = get_connection(db_session, integration.id, moved.id)
    assert moved_connection is not None
    assert moved_connection.status is IntegrationConnectionStatus.CONNECTED
    oauth_client = get_oauth_client(db_session, integration.id)
    assert oauth_client is not None
    assert read_oauth_client(oauth_client).client_id == "as-b-client-1"


def test_a_pending_sign_in_rejects_an_unstamped_replacement_client(
    db_session: Session,
    make_test_user: MakeTestUser,
    auth_server: FakeAuthorizationServer,
) -> None:
    """The SDK leaves a client unstamped when it registers at a resource
    origin on another host. A pending sign-in at as-a must not send its code
    and that client to as-a's token endpoint."""
    integration = _integration(db_session, auth_server)
    first = make_test_user("mcp_iss_unstamped_first")
    pending = make_test_user("mcp_iss_unstamped_pending")
    moved = make_test_user("mcp_iss_unstamped_moved")
    _sign_in(integration, first, db_session)
    pending_params = _authorize(
        start_integration_oauth(integration, pending, db_session)
    )
    auth_server.active = "as-b"
    start_integration_oauth(integration, moved, db_session)
    db_session.expire_all()
    oauth_client = get_oauth_client(db_session, integration.id)
    assert oauth_client is not None
    stored = read_oauth_client(oauth_client)
    assert OAUTH_METADATA_KEY not in stored.registration
    client_info = dict(stored.registration[OAUTH_CLIENT_INFO_KEY])
    client_info.pop("issuer")
    set_oauth_client_credentials__no_commit(
        db_session,
        oauth_client,
        client_id=stored.client_id,
        client_secret=stored.client_secret,
        registration={**stored.registration, OAUTH_CLIENT_INFO_KEY: client_info},
    )
    db_session.commit()

    with pytest.raises(OnyxError):
        _callback(pending, db_session, pending_params)

    assert len(auth_server.token_forms["as-a"]) == 1
    assert get_connection(db_session, integration.id, pending.id) is None


def test_a_late_registration_does_not_replace_a_newer_client(
    db_session: Session,
    make_test_user: MakeTestUser,
    auth_server: FakeAuthorizationServer,
) -> None:
    """A registration that started before another sign-in moved the client
    gets a conflict, not a server change."""
    integration = _integration(db_session, auth_server)
    first = make_test_user("mcp_iss_late_first")
    moved = make_test_user("mcp_iss_late_moved")
    _sign_in(integration, first, db_session)
    late = IntegrationTokenStorage(
        integration.id, first.id, replace_client_on_issuer_change=True
    )
    asyncio.run(late.get_client_info())
    auth_server.active = "as-b"
    _sign_in(integration, moved, db_session)

    with pytest.raises(MCPClientRegistrationConflict):
        asyncio.run(
            late.set_client_info(
                OAuthClientInformationFull(
                    client_id="late-client",
                    redirect_uris=[AnyUrl(mcp_oauth_redirect_uri())],
                    issuer=f"{auth_server.base_url}/as-c",
                )
            )
        )

    db_session.expire_all()
    oauth_client = get_oauth_client(db_session, integration.id)
    assert oauth_client is not None
    assert read_oauth_client(oauth_client).client_id == "as-b-client-1"
    moved_connection = get_connection(db_session, integration.id, moved.id)
    assert moved_connection is not None
    assert moved_connection.status is IntegrationConnectionStatus.CONNECTED


def test_sign_in_without_fresh_metadata_fails_instead_of_skipping_the_check(
    db_session: Session,
    make_test_user: MakeTestUser,
    auth_server: FakeAuthorizationServer,
) -> None:
    integration = _integration(db_session, auth_server)
    first = make_test_user("mcp_iss_stale_first")
    _sign_in(integration, first, db_session)
    auth_server.metadata_status = 404
    user = make_test_user("mcp_iss_stale")

    with pytest.raises(OnyxError) as error:
        start_integration_oauth(integration, user, db_session)

    assert error.value.extra == {"oauth_error": "discovery_failed"}


def test_provider_error_text_is_one_line(
    db_session: Session,
    make_test_user: MakeTestUser,
    auth_server: FakeAuthorizationServer,
) -> None:
    auth_server.callback_error = "access_denied"
    integration = _integration(db_session, auth_server)
    user = make_test_user("mcp_iss_one_line")
    params = _authorize(start_integration_oauth(integration, user, db_session))

    with pytest.raises(OnyxError) as error:
        _callback(
            user,
            db_session,
            {**params, "error_description": "Denied\nINFO forged log line"},
        )

    assert error.value.detail == "Denied INFO forged log line"


def test_a_tool_call_does_not_replace_the_client_of_an_old_server(
    db_session: Session,
    make_test_user: MakeTestUser,
    auth_server: FakeAuthorizationServer,
) -> None:
    """Only a sign-in start replaces the shared client. A tool call that sees
    another server leaves the client and the connections as they are."""
    integration = _integration(db_session, auth_server)
    user = make_test_user("mcp_iss_tool_call")
    _sign_in(integration, user, db_session)
    storage = IntegrationTokenStorage(integration.id, user.id)

    with pytest.raises(MCPClientRegistrationConflict):
        asyncio.run(
            storage.set_client_info(
                OAuthClientInformationFull(
                    client_id="as-b-client",
                    redirect_uris=[AnyUrl(mcp_oauth_redirect_uri())],
                    issuer=auth_server.issuer("as-b"),
                )
            )
        )

    db_session.expire_all()
    oauth_client = get_oauth_client(db_session, integration.id)
    assert oauth_client is not None
    assert read_oauth_client(oauth_client).client_id == "as-a-client-1"
    connection = get_connection(db_session, integration.id, user.id)
    assert connection is not None
    assert connection.status is IntegrationConnectionStatus.CONNECTED


def _registration_from_as_a(
    server: FakeAuthorizationServer, client_info: dict[str, Any]
) -> dict[str, Any]:
    issuer = server.issuer("as-a")
    return {
        OAUTH_CLIENT_INFO_KEY: client_info,
        OAUTH_METADATA_KEY: {
            "issuer": issuer,
            "authorization_endpoint": f"{issuer}/authorize",
            "token_endpoint": f"{issuer}/token",
        },
    }


def test_unstamped_registration_is_not_sent_to_a_new_server(
    db_session: Session,
    make_test_user: MakeTestUser,
    auth_server: FakeAuthorizationServer,
) -> None:
    """A registration from before issuer binding has no issuer. The stored
    metadata of its last sign-in binds it."""
    integration = _integration(
        db_session,
        auth_server,
        client_id="legacy-client",
        registration=_registration_from_as_a(
            auth_server,
            {
                "client_id": "legacy-client",
                "redirect_uris": [mcp_oauth_redirect_uri()],
                "token_endpoint_auth_method": "none",
            },
        ),
    )
    auth_server.active = "as-b"
    user = make_test_user("mcp_iss_unstamped")

    _sign_in(integration, user, db_session)

    [authorize_query] = auth_server.authorize_queries["as-b"]
    assert authorize_query["client_id"] == "as-b-client-1"
    assert all(
        form["client_id"] != "legacy-client" for form in auth_server.token_forms["as-b"]
    )
    assert get_connection(db_session, integration.id, user.id) is not None


def test_entered_client_is_not_sent_to_a_new_server(
    db_session: Session,
    make_test_user: MakeTestUser,
    auth_server: FakeAuthorizationServer,
) -> None:
    integration = _integration(
        db_session,
        auth_server,
        client_id="entered-client",
        client_secret="entered-secret",
        registration={
            OAUTH_METADATA_KEY: _registration_from_as_a(auth_server, {})[
                OAUTH_METADATA_KEY
            ]
        },
    )
    auth_server.active = "as-b"
    user = make_test_user("mcp_iss_entered")

    with pytest.raises(OnyxError) as error:
        start_integration_oauth(integration, user, db_session)

    assert error.value.extra == {"oauth_error": "issuer_changed"}
    # Onyx stops before it registers a client that nobody would use.
    assert "as-b" not in auth_server.registrations
    assert "as-b" not in auth_server.authorize_queries
    assert "as-b" not in auth_server.token_forms
    db_session.expire_all()
    oauth_client = get_oauth_client(db_session, integration.id)
    assert oauth_client is not None
    stored = read_oauth_client(oauth_client)
    assert (stored.client_id, stored.client_secret) == (
        "entered-client",
        "entered-secret",
    )


def test_client_metadata_document_client_moves_with_the_server(
    db_session: Session,
    make_test_user: MakeTestUser,
    auth_server: FakeAuthorizationServer,
) -> None:
    """A client metadata document id is portable, so a new server gets the
    same client and nothing registers."""
    with patch("onyx.server.features.mcp.client_metadata.WEB_DOMAIN", CIMD_WEB_DOMAIN):
        cimd_client_id = f"{CIMD_WEB_DOMAIN}/api/mcp/oauth/client-metadata"
        integration = _integration(
            db_session,
            auth_server,
            client_id=cimd_client_id,
            cimd_enabled=True,
            registration=_registration_from_as_a(
                auth_server,
                {
                    "client_id": cimd_client_id,
                    "redirect_uris": [mcp_oauth_redirect_uri()],
                    "token_endpoint_auth_method": "none",
                    "issuer": auth_server.issuer("as-a"),
                },
            ),
        )
        auth_server.active = "as-b"
        user = make_test_user("mcp_iss_cimd")
        _sign_in(integration, user, db_session)

    assert "as-b" not in auth_server.registrations
    assert auth_server.authorize_queries["as-b"][-1]["client_id"] == cimd_client_id
    [token_form] = auth_server.token_forms["as-b"]
    assert token_form["client_id"] == cimd_client_id
    assert get_connection(db_session, integration.id, user.id) is not None
