"""MCP OAuth against a real local authorization server: the callback issuer
check (RFC 9207) and authorization server changes. The server runs two
issuers (``/as-a``, ``/as-b``); its resource metadata names the active one."""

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
from onyx.db.integration_connection import get_connection, get_oauth_client
from onyx.db.models import Integration, User
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.connection_models import (
    OAUTH_CLIENT_INFO_KEY,
    OAUTH_METADATA_KEY,
    read_oauth_client,
)
from onyx.integrations.oauth import start_integration_oauth
from onyx.server.features.integrations.connections_api import oauth_callback
from onyx.server.features.integrations.models import IntegrationOAuthCallbackRequest
from onyx.server.features.mcp.client_metadata import mcp_oauth_redirect_uri
from onyx.server.features.mcp.oauth import (
    IntegrationTokenStorage,
    MCPClientRegistrationConflict,
)
from onyx.server.security.models import SSRFProtectionLevel, outbound_ssrf_params
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.integration_helpers import (
    give_access,
    make_mcp_integration,
)
from tests.external_dependency_unit.integrations.conftest import new_oauth_client

CallbackIss = Literal["correct", "missing", "other"]
CIMD_WEB_DOMAIN = "https://onyx.example.test"
CONNECTED = IntegrationConnectionStatus.CONNECTED


class FakeAuthorizationServer(BaseModel):
    base_url: str
    active: str = "as-a"
    iss_supported: bool = True
    callback_iss: CallbackIss = "correct"
    callback_error: str | None = None
    registrations: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    authorize_queries: dict[str, list[dict[str, str]]] = Field(default_factory=dict)
    token_forms: dict[str, list[dict[str, str]]] = Field(default_factory=dict)

    def issuer(self, name: str) -> str:
        return f"{self.base_url}/{name}"

    def reset(self) -> None:
        for name, value in FakeAuthorizationServer(base_url=self.base_url):
            setattr(self, name, value)


def _app(server: FakeAuthorizationServer) -> FastAPI:
    app = FastAPI()

    @app.api_route("/mcp", methods=["GET", "POST"])
    def mcp() -> Response:
        prm = f"{server.base_url}/.well-known/oauth-protected-resource/mcp"
        return Response(
            status_code=401,
            headers={"WWW-Authenticate": f'Bearer resource_metadata="{prm}"'},
        )

    @app.get("/.well-known/oauth-protected-resource/mcp")
    def protected_resource() -> dict[str, Any]:
        return {
            "resource": f"{server.base_url}/mcp",
            "authorization_servers": [server.issuer(server.active)],
        }

    @app.get("/.well-known/oauth-authorization-server/{name}")
    def metadata(name: str) -> dict[str, Any]:
        issuer = server.issuer(name)
        return {
            "issuer": issuer,
            "authorization_endpoint": f"{issuer}/authorize",
            "token_endpoint": f"{issuer}/token",
            "registration_endpoint": f"{issuer}/register",
            "code_challenge_methods_supported": ["S256"],
            "authorization_response_iss_parameter_supported": server.iss_supported,
        }

    @app.post("/{name}/register")
    async def register(name: str, request: Request) -> JSONResponse:
        registered = server.registrations.setdefault(name, [])
        registered.append(await request.json())
        client_id = f"{name}-client-{len(registered)}"
        return JSONResponse({**registered[-1], "client_id": client_id}, 201)

    @app.get("/{name}/authorize")
    def authorize(name: str, request: Request) -> RedirectResponse:
        query = dict(request.query_params)
        server.authorize_queries.setdefault(name, []).append(query)
        params = {"state": query["state"]}
        if server.callback_error:
            params |= {"error": server.callback_error, "error_description": "x"}
        else:
            params["code"] = f"{name}-code"
        if server.callback_iss != "missing":
            other = server.callback_iss == "other"
            params["iss"] = server.issuer("attacker" if other else name)
        return RedirectResponse(f"{query['redirect_uri']}?{urlencode(params)}")

    @app.post("/{name}/token")
    async def token(name: str, request: Request) -> dict[str, Any]:
        form = await request.form()
        server.token_forms.setdefault(name, []).append(
            {key: str(value) for key, value in form.items()}
        )
        return {"access_token": f"{name}-access", "token_type": "Bearer"}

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
    client_id: str | None = None,
    registration: dict[str, Any] | None = None,
    *,
    server: FakeAuthorizationServer,
    client_secret: str | None = None,
    cimd_enabled: bool = False,
) -> Integration:
    oauth_client = new_oauth_client(
        IntegrationOAuthProviderMode.DISCOVERY,
        client_id=client_id,
        client_secret=client_secret,
        registration=registration,
    )
    oauth_client.cimd_enabled = cimd_enabled
    integration, _ = make_mcp_integration(
        db_session,
        server_url=f"{server.base_url}/mcp",
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.OAUTH2,
        oauth_client=oauth_client,
    )
    give_access(db_session, [integration])
    return integration


def _start(integration: Integration, user: User, db_session: Session) -> dict:
    """Starts a sign-in and returns the query of the provider's redirect."""
    url = start_integration_oauth(integration, user, db_session)
    location = urlparse(httpx.get(url).headers["location"])
    assert f"{location.scheme}://{location.netloc}{location.path}" == (
        mcp_oauth_redirect_uri()
    )
    return {key: values[0] for key, values in parse_qs(location.query).items()}


def _callback(user: User, db_session: Session, params: dict[str, str]) -> None:
    request = Request({"type": "http"})
    request.state.token_scopes = [Permission.MANAGE_ACTIONS]
    # The fake MCP server refuses every token; these tests check the sign-in,
    # not the tool list that follows it.
    with patch("onyx.integrations.oauth.fetch_and_save_unloaded_mcp_actions"):
        oauth_callback(
            request,
            IntegrationOAuthCallbackRequest.model_validate(params),
            user,
            db_session,
        )


def _sign_in(integration: Integration, user: User, db_session: Session) -> dict:
    params = _start(integration, user, db_session)
    _callback(user, db_session, params)
    return params


def _status(
    db_session: Session, integration: Integration, user: User
) -> IntegrationConnectionStatus | None:
    db_session.expire_all()
    connection = get_connection(db_session, integration.id, user.id)
    return connection.status if connection else None


def _stored_client(db_session: Session, integration: Integration) -> tuple:
    db_session.expire_all()
    oauth_client = get_oauth_client(db_session, integration.id)
    assert oauth_client is not None
    stored = read_oauth_client(oauth_client)
    return stored.client_id, stored.client_secret


def _registration_from_as_a(
    server: FakeAuthorizationServer, client_info: dict[str, Any] | None = None
) -> dict[str, Any]:
    """A stored client whose last sign-in was at as-a."""
    issuer = server.issuer("as-a")
    metadata = {
        "issuer": issuer,
        "authorization_endpoint": f"{issuer}/authorize",
        "token_endpoint": f"{issuer}/token",
    }
    if client_info is None:
        return {OAUTH_METADATA_KEY: metadata}
    client_info |= {
        "redirect_uris": [mcp_oauth_redirect_uri()],
        "token_endpoint_auth_method": "none",
    }
    return {OAUTH_CLIENT_INFO_KEY: client_info, OAUTH_METADATA_KEY: metadata}


@pytest.mark.parametrize(
    ("iss_supported", "callback_iss"), [(True, "correct"), (False, "missing")]
)
def test_sign_in_with_a_valid_issuer_completes(
    db_session: Session,
    make_test_user: MakeTestUser,
    auth_server: FakeAuthorizationServer,
    iss_supported: bool,
    callback_iss: CallbackIss,
) -> None:
    """A missing ``iss`` is accepted when the server does not advertise it."""
    auth_server.iss_supported = iss_supported
    auth_server.callback_iss = callback_iss
    integration = _integration(db_session, server=auth_server)
    user = make_test_user("mcp_iss_ok")

    _sign_in(integration, user, db_session)

    [registration] = auth_server.registrations["as-a"]
    assert registration["application_type"] == "web"
    [token_form] = auth_server.token_forms["as-a"]
    assert token_form["code"] == "as-a-code"
    assert _status(db_session, integration, user) is CONNECTED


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
    integration = _integration(db_session, server=auth_server)
    user = make_test_user("mcp_iss_rejected")
    params = _start(integration, user, db_session)

    with pytest.raises(OnyxError) as error:
        _callback(user, db_session, params)
    # The rejected response used up the attempt.
    with pytest.raises(OnyxError) as replay:
        _callback(user, db_session, {**params, "iss": auth_server.issuer("as-a")})

    assert error.value.extra == {"oauth_error": oauth_error}
    assert replay.value.extra != error.value.extra
    assert "as-a" not in auth_server.token_forms
    assert _status(db_session, integration, user) is None


@pytest.mark.parametrize("callback_iss", ["correct", "missing", "other"])
def test_provider_error_is_shown_unless_a_different_server_sent_it(
    db_session: Session,
    make_test_user: MakeTestUser,
    auth_server: FakeAuthorizationServer,
    callback_iss: CallbackIss,
) -> None:
    """An error response can omit iss even when the server advertises it."""
    auth_server.callback_error = "access_denied"
    auth_server.callback_iss = callback_iss
    integration = _integration(db_session, server=auth_server)
    user = make_test_user("mcp_iss_provider_error")
    params = _start(integration, user, db_session)

    with pytest.raises(OnyxError) as error:
        _callback(user, db_session, {**params, "error_description": "Provider\ntext"})

    if callback_iss != "other":
        assert error.value.detail == (
            f"The sign-in to {integration.name} was cancelled or denied. Try again. "
            f"Error from {integration.name}: Provider text"
        )
        assert error.value.extra == {"oauth_error": "access_denied"}
    else:
        assert "Provider" not in error.value.detail
        assert error.value.extra == {"oauth_error": "issuer_mismatch"}


def test_shared_registration_moves_to_a_new_authorization_server(
    db_session: Session,
    make_test_user: MakeTestUser,
    auth_server: FakeAuthorizationServer,
) -> None:
    """The next sign-in start replaces the client and resets every
    connection. A sign-in left pending at as-a is rejected before its code
    and the new client go to as-a's token endpoint."""
    integration = _integration(db_session, server=auth_server)
    first, pending, moved = (make_test_user(f"mcp_iss_move_{n}") for n in range(3))
    _sign_in(integration, first, db_session)
    pending_params = _start(integration, pending, db_session)

    auth_server.active = "as-b"
    _sign_in(integration, moved, db_session)
    with pytest.raises(OnyxError):
        _callback(pending, db_session, pending_params)

    assert len(auth_server.registrations["as-b"]) == 1
    assert len(auth_server.token_forms["as-a"]) == 1
    assert _stored_client(db_session, integration)[0] == "as-b-client-1"
    assert _status(db_session, integration, first) is (
        IntegrationConnectionStatus.NEEDS_RECONNECT
    )
    assert _status(db_session, integration, pending) is None
    assert _status(db_session, integration, moved) is CONNECTED


def test_metadata_stored_by_one_sign_in_does_not_break_a_pending_one(
    db_session: Session,
    make_test_user: MakeTestUser,
    auth_server: FakeAuthorizationServer,
) -> None:
    """The first completed sign-in stores the metadata, which binds an
    unstamped client to its issuer. A sign-in that started before still
    completes."""
    integration = _integration(
        db_session, "entered-client", server=auth_server, client_secret="s"
    )
    first, second = make_test_user("mcp_iss_p1"), make_test_user("mcp_iss_p2")
    first_params = _start(integration, first, db_session)
    second_params = _start(integration, second, db_session)

    _callback(first, db_session, first_params)
    _callback(second, db_session, second_params)

    assert _status(db_session, integration, second) is CONNECTED


def test_a_tool_call_or_a_late_registration_does_not_replace_the_client(
    db_session: Session,
    make_test_user: MakeTestUser,
    auth_server: FakeAuthorizationServer,
) -> None:
    """Only a sign-in start replaces the shared client, and only from the
    client it loaded."""
    integration = _integration(db_session, server=auth_server)
    first, moved = make_test_user("mcp_iss_late_1"), make_test_user("mcp_iss_late_2")
    _sign_in(integration, first, db_session)

    def new_client(name: str) -> OAuthClientInformationFull:
        return OAuthClientInformationFull(
            client_id=f"{name}-late",
            redirect_uris=[AnyUrl(mcp_oauth_redirect_uri())],
            issuer=auth_server.issuer(name),
        )

    tool_call = IntegrationTokenStorage(integration.id, first.id)
    with pytest.raises(MCPClientRegistrationConflict):
        asyncio.run(tool_call.set_client_info(new_client("as-b")))
    assert _status(db_session, integration, first) is CONNECTED

    late = IntegrationTokenStorage(
        integration.id, first.id, replace_client_on_issuer_change=True
    )
    asyncio.run(late.get_client_info())
    auth_server.active = "as-b"
    _sign_in(integration, moved, db_session)
    with pytest.raises(MCPClientRegistrationConflict):
        asyncio.run(late.set_client_info(new_client("as-c")))

    assert _stored_client(db_session, integration)[0] == "as-b-client-1"
    assert _status(db_session, integration, moved) is CONNECTED


def test_unstamped_registration_is_not_sent_to_a_new_server(
    db_session: Session,
    make_test_user: MakeTestUser,
    auth_server: FakeAuthorizationServer,
) -> None:
    """A registration from before issuer binding has no issuer. The stored
    metadata of its last sign-in binds it."""
    registration = _registration_from_as_a(auth_server, {"client_id": "legacy"})
    integration = _integration(db_session, "legacy", registration, server=auth_server)
    auth_server.active = "as-b"
    user = make_test_user("mcp_iss_unstamped")

    _sign_in(integration, user, db_session)

    [token_form] = auth_server.token_forms["as-b"]
    assert token_form["client_id"] == "as-b-client-1"


def test_entered_client_is_not_sent_to_a_new_server(
    db_session: Session,
    make_test_user: MakeTestUser,
    auth_server: FakeAuthorizationServer,
) -> None:
    integration = _integration(
        db_session,
        "entered-client",
        _registration_from_as_a(auth_server),
        server=auth_server,
        client_secret="entered-secret",
    )
    auth_server.active = "as-b"

    with pytest.raises(OnyxError) as error:
        start_integration_oauth(integration, make_test_user("mcp_iss_ec"), db_session)

    assert error.value.extra == {"oauth_error": "issuer_changed"}
    # Onyx stops before it registers a client that nobody would use.
    assert auth_server.registrations == {}
    assert _stored_client(db_session, integration) == (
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
    client_id = f"{CIMD_WEB_DOMAIN}/api/mcp/oauth/client-metadata"
    with patch("onyx.server.features.mcp.client_metadata.WEB_DOMAIN", CIMD_WEB_DOMAIN):
        registration = _registration_from_as_a(
            auth_server, {"client_id": client_id, "issuer": auth_server.issuer("as-a")}
        )
        integration = _integration(
            db_session, client_id, registration, server=auth_server, cimd_enabled=True
        )
        auth_server.active = "as-b"
        _sign_in(integration, make_test_user("mcp_iss_cimd"), db_session)

    assert auth_server.registrations == {}
    [token_form] = auth_server.token_forms["as-b"]
    assert token_form["client_id"] == client_id
