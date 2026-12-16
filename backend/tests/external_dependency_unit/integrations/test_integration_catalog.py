"""Integrations from the Onyx catalog: one integration with one MCP server for
each product, one sign-in for all of them, and the scopes that the servers publish.
The servers are the mock vendor in tests/integration/mock_services."""

import asyncio
import base64
import hashlib
import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Generator
from io import BytesIO
from pathlib import Path
from typing import Any, cast
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy.orm import Session

from onyx.agents.tools import ToolInvocation
from onyx.auth.permissions import has_global_permission
from onyx.configs.constants import FileOrigin, MessageType
from onyx.db.access import is_chat_output_file_of_session
from onyx.db.chat import (
    create_chat_session,
    create_new_chat_message,
    delete_chat_session,
    get_or_create_root_message,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    IntegrationActionPolicyValue,
    IntegrationActionSource,
    IntegrationAuthMethod,
    IntegrationAuthMode,
    IntegrationConnectionStatus,
    IntegrationOAuthProviderMode,
    MCPTransport,
    Permission,
    PluginInstallationPolicy,
)
from onyx.db.file_record import get_filerecord_by_file_id
from onyx.db.integration import (
    list_integration_actions,
    list_mcp_servers,
    mark_actions_unavailable__no_commit,
    replace_integration_actions__no_commit,
    set_policy_rows__no_commit,
)
from onyx.db.integration_access import is_member_private
from onyx.db.integration_connection import get_connection, get_oauth_client
from onyx.db.integration_policy import get_policy_rows
from onyx.db.models import (
    Integration,
    IntegrationAction,
    MCPServer,
    User,
    UserFile,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.file_store import get_default_file_store
from onyx.file_store.models import ChatFileType
from onyx.integrations import integration_catalog
from onyx.integrations.access import set_member_on__no_commit
from onyx.integrations.call_credentials import resolve_call_credentials
from onyx.integrations.connection_models import read_oauth_client
from onyx.integrations.connections import ConnectionProblem
from onyx.integrations.integration_catalog import catalog_product_of
from onyx.integrations.kinds.mcp_server import McpServerKindHandler
from onyx.integrations.kinds.models import ChatToolContext
from onyx.integrations.models import (
    ActionSettings,
    ApprovalMode,
    CatalogIntegration,
    EffectivePolicy,
    IntegrationActionSpec,
    LinkValue,
    McpServerActions,
)
from onyx.integrations.oauth import complete_integration_oauth, start_integration_oauth
from onyx.integrations.policy import resolve_action_policies
from onyx.integrations.service import (
    admin_actions,
    admin_detail,
    catalog_sign_in_scopes,
    catalog_views,
    create_integration__no_commit,
    get_member_integration,
    list_admin_integrations,
    load_unloaded_mcp_actions,
    member_actions,
    member_view,
    refresh_actions__no_commit,
    set_availability__no_commit,
    update_integration__no_commit,
)
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import ToolResult
from onyx.server.features.integrations import api as member_api
from onyx.server.features.integrations.models import (
    CatalogIntegrationView,
    CatalogProductInput,
    IntegrationAvailability,
    IntegrationAvailabilityUpdate,
    IntegrationCreate,
    IntegrationStateReason,
    IntegrationUpdate,
    McpServerConfigInput,
    McpServerConfigView,
    MemberIntegrationState,
    OAuthClientInput,
)
from onyx.server.features.mcp import api as mcp_api
from onyx.server.features.mcp.oauth import IntegrationTokenStorage
from onyx.server.features.sandbox import harness_factory
from onyx.server.features.sandbox.harness_base import (
    SandboxFileNotFoundError,
    SandboxFileTooLargeError,
)
from onyx.server.features.sandbox.models import HarnessSandboxRef
from onyx.server.security.models import SSRFProtectionLevel
from onyx.tools.models import CustomToolCallSummary, IntegrationActionRef, ToolContext
from onyx.tools.tool_implementations.file_reader.file_reader_tool import (
    FileReaderTool,
)
from onyx.tools.tool_implementations.mcp import file_references
from onyx.tools.tool_implementations.mcp.file_references import FILE_REFERENCE_SCHEMA
from onyx.tools.tool_implementations.mcp.mcp_tool import MCPTool
from onyx.tools.tool_implementations.sandbox.shapes import SHELL_SHAPES
from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.integration_helpers import (
    delete_integrations,
    make_mcp_integration,
)

MOCK_VENDOR_SCRIPT = (
    Path(__file__).resolve().parents[2]
    / "integration"
    / "mock_services"
    / "mcp_test_server"
    / "run_mock_mcp_vendor.py"
)
SEND_SCOPE = "mock.mail.send"
CLIENT_ID = "mock-vendor-client"
CLIENT_SECRET = "mock-vendor-secret"
GOOGLE = "google_workspace"
MOCK_CLIENT = OAuthClientInput(
    provider_mode=IntegrationOAuthProviderMode.DISCOVERY,
    client_id=CLIENT_ID,
    client_secret=CLIENT_SECRET,
)
ONYX_CLIENT = OAuthClientInput(provider_mode=IntegrationOAuthProviderMode.ONYX)


@pytest.fixture(scope="module")
def vendor() -> Generator[str, None, None]:
    """The base URL of a running mock vendor."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    # The mock reads MOCK_MCP_VENDOR_PORT before its argument.
    process = subprocess.Popen(
        [sys.executable, str(MOCK_VENDOR_SCRIPT), str(port)],
        env={**os.environ, "MOCK_MCP_VENDOR_PORT": str(port)},
    )
    base_url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 20
        while True:
            try:
                if httpx.get(f"{base_url}/healthz", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            if process.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError("The mock MCP vendor did not start")
            time.sleep(0.1)  # test-flakes: allow the mock sends no start event
        yield base_url
    finally:
        process.terminate()
        process.wait(timeout=10)


def _use_google(monkeypatch: pytest.MonkeyPatch, entry: CatalogIntegration) -> None:
    """Put a Google entry in the catalog, with the URL index of its products."""
    monkeypatch.setitem(integration_catalog.CATALOG, GOOGLE, entry)
    monkeypatch.setattr(
        integration_catalog,
        "PRODUCTS_BY_URL",
        integration_catalog.products_by_url(integration_catalog.CATALOG.values()),
    )


@pytest.fixture(autouse=True)
def _google_at_the_vendor(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In a test with the mock vendor, Gmail is its mail server and Drive its
    files server. A test without it reaches no server: each discovery fails
    at once."""
    if "vendor" not in request.fixturenames:

        def unreachable(*_args: object, **_kwargs: object) -> None:
            raise httpx.ConnectError("No MCP server in this test")

        for module in (
            "onyx.integrations.kinds.mcp_server",
            "onyx.integrations.service",
        ):
            monkeypatch.setattr(f"{module}.discover_mcp_tools", unreachable)
        return
    vendor = request.getfixturevalue("vendor")
    urls = {"gmail": f"{vendor}/mail/mcp", "drive": f"{vendor}/files/mcp"}
    google = integration_catalog.CATALOG[GOOGLE]
    _use_google(
        monkeypatch,
        google.model_copy(
            update={
                "products": tuple(
                    product.model_copy(
                        update={"url": urls[product.key], "scopes": None}
                        if product.key in urls
                        else {}
                    )
                    for product in google.products
                )
            }
        ),
    )


def _product_keys(servers: list[MCPServer]) -> list[str]:
    """The catalog product of each server."""
    keys = []
    for server in servers:
        match = catalog_product_of(server.server_url)
        assert match is not None
        keys.append(match.product.key)
    return keys


def _actions(db_session: Session, integration: Integration) -> set[str]:
    """Each available action as ``<product name>__<tool>``, the model name of
    its tool without ``mcp__``."""
    products: dict[int, str] = {}
    for server in list_mcp_servers(integration.id, db_session):
        match = catalog_product_of(server.server_url)
        assert match is not None
        products[server.id] = match.product.name
    return {
        f"{products[action.mcp_server_id]}__{action.key}"
        for action in list_integration_actions(integration.id, db_session)
        if action.mcp_server_id is not None and action.available
    }


def _server_id(db_session: Session, integration: Integration, product: str) -> int:
    servers = list_mcp_servers(integration.id, db_session)
    (server_id,) = [
        server.id
        for server, key in zip(servers, _product_keys(servers), strict=True)
        if key == product
    ]
    return server_id


@pytest.fixture(autouse=True)
def _loopback_allowed() -> Generator[None, None, None]:
    # The mock vendor listens on loopback, which only Disabled allows.
    with patch(
        "onyx.server.features.mcp.ssrf.get_security_settings",
        return_value=MagicMock(ssrf_protection_level=SSRFProtectionLevel.DISABLED),
    ):
        yield


@pytest.fixture
def admin(make_test_user: MakeTestUser) -> User:
    return make_test_user("catalog-admin", is_admin=True)


def _status(vendor: str) -> dict:
    return httpx.get(f"{vendor}/test/status").json()


def _products(**enabled: bool) -> list[CatalogProductInput]:
    """Gmail and Drive, which a test with the mock vendor finds on the mock's
    mail and files servers (``_google_at_the_vendor``); each other product
    off unless named."""
    return [
        CatalogProductInput(key="gmail"),
        CatalogProductInput(key="drive"),
        *(
            CatalogProductInput(
                key=product.key, enabled=enabled.get(product.key, False)
            )
            for product in integration_catalog.CATALOG[GOOGLE].products
            if product.key not in ("gmail", "drive")
        ),
    ]


def _create(
    db_session: Session,
    admin: User,
    products: list[CatalogProductInput] | None,
    oauth_client: OAuthClientInput | None = MOCK_CLIENT,
    *,
    policy: IntegrationAvailability | None = None,
) -> Integration:
    integration = create_integration__no_commit(
        admin,
        IntegrationCreate(
            state=policy,
            name="Google Workspace",
            auth_mode=IntegrationAuthMode.INDIVIDUAL,
            auth_method=IntegrationAuthMethod.OAUTH2,
            oauth_client=oauth_client,
            config=McpServerConfigInput(catalog_key=GOOGLE, products=products),
        ),
        db_session,
    )
    db_session.commit()
    load_unloaded_mcp_actions(integration.id, admin, db_session)
    return integration


def _set_products(
    db_session: Session,
    admin: User,
    integration: Integration,
    *products: CatalogProductInput,
) -> None:
    update_integration__no_commit(
        admin,
        integration.id,
        IntegrationUpdate(
            config=McpServerConfigInput(catalog_key=GOOGLE, products=list(products))
        ),
        db_session,
    )
    db_session.commit()


def _onyx_google(monkeypatch: pytest.MonkeyPatch, vendor: str) -> None:
    """Cloud, with Onyx's own Google client: the mock's client. The catalog's
    Google entry lives on the mock: Gmail on its mail server, Drive (which
    needs a scope that Onyx's client is not approved for) on its files
    server, and the mock is its authorization server."""
    monkeypatch.setattr(integration_catalog, "MULTI_TENANT", True)
    monkeypatch.setitem(
        integration_catalog._ONYX_CLIENTS, "google", (CLIENT_ID, CLIENT_SECRET)
    )
    google = integration_catalog.CATALOG[GOOGLE]
    urls = {"gmail": f"{vendor}/mail/mcp", "drive": f"{vendor}/files/mcp"}
    _use_google(
        monkeypatch,
        google.model_copy(
            update={
                "authorization_server": vendor,
                "products": tuple(
                    product.model_copy(
                        update={
                            "url": urls.get(product.key, product.url),
                            "default_on": product.key in urls,
                            "onyx_client": product.key == "gmail",
                            "scopes": (
                                ("mock.mail.read",)
                                if product.key == "gmail"
                                else product.scopes
                            ),
                        }
                    )
                    for product in google.products
                ),
            }
        ),
    )


def _authorize(vendor: str, authorization_url: str) -> tuple[str, str]:
    """Follow the authorization URL to the mock; returns the code and state
    of its redirect."""
    assert authorization_url.startswith(vendor)
    response = httpx.get(authorization_url)
    assert response.status_code == 302, response.text
    query = parse_qs(urlparse(response.headers["location"]).query)
    return query["code"][0], query["state"][0]


def _sign_in(
    db_session: Session, vendor: str, integration: Integration, user: User
) -> dict[str, str]:
    """Sign in, load the actions, and return the authorize request's query."""
    url = start_integration_oauth(integration, user, db_session)
    code, state = _authorize(vendor, url)
    complete_integration_oauth(code, state, user, db_session)
    load_unloaded_mcp_actions(integration.id, user, db_session)
    return _status(vendor)["authorize_requests"][-1]["params"]


def _tools(
    db_session: Session,
    integration: Integration,
    user: User,
    chat_session_id: UUID | None = None,
) -> dict[str, MCPTool]:
    db_session.refresh(integration)
    credentials = resolve_call_credentials(integration, user, db_session)
    assert not isinstance(credentials, ConnectionProblem)
    tools = McpServerKindHandler().build_chat_tools(
        integration,
        list_integration_actions(integration.id, db_session),
        ChatToolContext(
            user_id=user.id, chat_session_id=chat_session_id, credentials=credentials
        ),
        db_session,
    )
    return {
        tool.name.removeprefix("mcp__"): tool
        for tool in tools
        if isinstance(tool, MCPTool)
    }


def _run(
    tool: MCPTool, context: ToolContext | None = None, /, **arguments: Any
) -> ToolResult:
    result = tool.run(
        ToolInvocation(
            call_id="call",
            arguments=dict(arguments),
            cancellation=CancellationSignal(),
            update=lambda _: None,
        ),
        context or ToolContext(),
    )
    assert isinstance(result, ToolResult)
    return result


def _connection_status(
    db_session: Session, integration: Integration, user: User
) -> IntegrationConnectionStatus:
    db_session.expire_all()
    connection = get_connection(db_session, integration.id, user.id)
    assert connection is not None
    return connection.status


def test_catalog_marks_what_onyx_client_cannot_serve(
    admin: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(integration_catalog, "MULTI_TENANT", False)
    own = _catalog_view(admin, GOOGLE)
    assert [p.key for p in own.products] == [
        "gmail",
        "drive",
        "docs",
        "sheets",
        "slides",
        "calendar",
        "tasks",
    ]
    assert all(p.allowed for p in own.products) and not own.onyx_client_available
    assert own.redirect_uri.endswith("/mcp/oauth/callback")

    monkeypatch.setattr(integration_catalog, "MULTI_TENANT", True)
    monkeypatch.setitem(
        integration_catalog._ONYX_CLIENTS, "google", (CLIENT_ID, CLIENT_SECRET)
    )
    cloud = _catalog_view(admin, GOOGLE)
    assert cloud.onyx_client_available
    assert {p.key for p in cloud.products if p.allowed} == {
        "calendar",
        "docs",
        "sheets",
        "slides",
    }
    assert {p.reason for p in cloud.products if not p.allowed} == {
        IntegrationStateReason.NEEDS_OWN_CLIENT
    }


def test_cloud_without_an_onyx_client_shows_each_entry_as_self_hosted(
    db_session: Session, admin: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(integration_catalog, "_ONYX_CLIENTS", {})
    monkeypatch.setattr(integration_catalog, "MULTI_TENANT", False)
    self_hosted = catalog_views(admin)
    monkeypatch.setattr(integration_catalog, "MULTI_TENANT", True)

    cloud = catalog_views(admin)
    assert cloud == self_hosted
    assert not any(entry.onyx_client_available for entry in cloud)
    assert all(product.allowed for entry in cloud for product in entry.products)
    integration = _create(
        db_session,
        admin,
        None,
        oauth_client=None,
        policy=IntegrationAvailability.AVAILABLE,
    )
    config = admin_detail(admin, integration, db_session).config
    assert isinstance(config, McpServerConfigView)
    assert not config.uses_onyx_client
    assert all(product.allowed for product in config.products)
    assert IntegrationStateReason.NEEDS_OWN_CLIENT not in {
        product.reason for product in config.products
    }
    (view,) = [
        v for v in list_admin_integrations(admin, db_session) if v.id == integration.id
    ]
    assert view.setup_reason is IntegrationStateReason.MISSING_CLIENT


def test_create_from_the_catalog_adds_one_server_for_each_product(
    db_session: Session, admin: User
) -> None:
    integration = _create(db_session, admin, None)

    servers = list_mcp_servers(integration.id, db_session)
    catalog = integration_catalog.CATALOG[GOOGLE].products
    assert [
        (key, s.server_url, s.enabled, s.name)
        for key, s in zip(_product_keys(servers), servers, strict=True)
    ] == [(product.key, product.url, True, product.name) for product in catalog]
    detail = admin_detail(admin, integration, db_session)
    config = detail.config
    assert isinstance(config, McpServerConfigView)
    assert config.catalog_key == GOOGLE and config.server_url == catalog[0].url
    assert all(product.allowed for product in config.products)
    assert detail.catalog_key == GOOGLE


def test_a_server_added_by_url_at_a_catalog_product_is_that_product(
    db_session: Session, admin: User
) -> None:
    drive = integration_catalog.CATALOG[GOOGLE].product("drive")
    assert drive is not None
    integration = create_integration__no_commit(
        admin,
        IntegrationCreate(
            name="My Drive",
            auth_mode=IntegrationAuthMode.INDIVIDUAL,
            auth_method=IntegrationAuthMethod.OAUTH2,
            oauth_client=MOCK_CLIENT,
            # A host in another case and a trailing slash name the same server.
            config=McpServerConfigInput(
                server_url=drive.url.replace("drivemcp", "DriveMCP") + "/"
            ),
        ),
        db_session,
    )
    db_session.commit()

    (server,) = list_mcp_servers(integration.id, db_session)
    assert server.name == "Drive"
    detail = admin_detail(admin, integration, db_session)
    assert detail.catalog_key == GOOGLE
    config = detail.config
    assert isinstance(config, McpServerConfigView) and config.catalog_key == GOOGLE
    assert {p.key: p.enabled for p in config.products} == {
        product.key: product.key == "drive"
        for product in integration_catalog.CATALOG[GOOGLE].products
    }
    member = member_view(admin, integration, db_session)
    assert member.catalog_key == GOOGLE and member.server_url is None
    assert [(p.key, p.name) for p in member.products] == [("drive", "Drive")]


def test_a_catalog_server_at_another_url_makes_its_integration_custom(
    db_session: Session, admin: User, vendor: str
) -> None:
    integration = _add_from_catalog(db_session, admin, "linear")
    assert admin_detail(admin, integration, db_session).catalog_key == "linear"

    update_integration__no_commit(
        admin,
        integration.id,
        IntegrationUpdate(
            config=McpServerConfigInput(server_url=f"{vendor}/no-such-server/mcp")
        ),
        db_session,
    )
    db_session.commit()

    detail = admin_detail(admin, integration, db_session)
    assert detail.catalog_key is None
    config = detail.config
    assert isinstance(config, McpServerConfigView)
    assert (config.catalog_key, config.products) == (None, [])
    (server,) = list_mcp_servers(integration.id, db_session)
    assert server.name == integration.name
    assert member_view(admin, integration, db_session).server_url == (
        f"{vendor}/no-such-server/mcp"
    )


def test_an_integration_holds_the_servers_of_one_catalog_entry(
    db_session: Session, admin: User
) -> None:
    integration = _create(db_session, admin, None)
    with pytest.raises(OnyxError) as refused:
        update_integration__no_commit(
            admin,
            integration.id,
            IntegrationUpdate(config=McpServerConfigInput(catalog_key="linear")),
            db_session,
        )
    assert refused.value.status_code == 400
    db_session.rollback()
    assert admin_detail(admin, integration, db_session).catalog_key == GOOGLE


def test_a_catalog_key_and_a_server_url_together_are_refused() -> None:
    with pytest.raises(ValidationError):
        McpServerConfigInput(catalog_key=GOOGLE, server_url="https://example.com/mcp")


def test_rename_keeps_the_product_names(db_session: Session, admin: User) -> None:
    integration = _create(db_session, admin, None)
    update_integration__no_commit(
        admin, integration.id, IntegrationUpdate(name="Workspace"), db_session
    )
    db_session.commit()
    assert list_mcp_servers(integration.id, db_session)[0].name == "Gmail"


def test_a_member_row_names_only_the_products_that_are_on(
    db_session: Session, admin: User
) -> None:
    integration = _create(db_session, admin, None)
    _set_products(
        db_session, admin, integration, CatalogProductInput(key="drive", enabled=False)
    )

    products = member_view(admin, integration, db_session).products

    assert [(p.key, p.name) for p in products] == [
        (product.key, product.name)
        for product in integration_catalog.CATALOG[GOOGLE].products
        if product.key != "drive"
    ]


def test_a_catalog_product_has_no_server_until_it_comes_on(
    db_session: Session, admin: User
) -> None:
    integration = _create(db_session, admin, None)
    tasks = _server_id(db_session, integration, "tasks")
    db_session.delete(
        next(s for s in list_mcp_servers(integration.id, db_session) if s.id == tasks)
    )
    db_session.commit()

    _set_products(db_session, admin, integration, CatalogProductInput(key="gmail"))

    assert "tasks" not in _product_keys(list_mcp_servers(integration.id, db_session))
    config = admin_detail(admin, integration, db_session).config
    assert isinstance(config, McpServerConfigView)
    assert {p.key: p.enabled for p in config.products}["tasks"] is False

    _set_products(db_session, admin, integration, CatalogProductInput(key="tasks"))
    tasks_server = next(
        s
        for s in list_mcp_servers(integration.id, db_session)
        if s.id == _server_id(db_session, integration, "tasks")
    )
    assert (tasks_server.enabled, tasks_server.name) == (True, "Tasks")


def test_a_catalog_integration_that_needs_a_client_and_has_none_needs_setup(
    db_session: Session, admin: User
) -> None:
    integration = _create(
        db_session,
        admin,
        None,
        oauth_client=None,
        policy=IntegrationAvailability.AVAILABLE,
    )

    (view,) = [
        v for v in list_admin_integrations(admin, db_session) if v.id == integration.id
    ]
    assert (view.state, view.setup_reason) == (
        IntegrationAvailability.AVAILABLE,
        IntegrationStateReason.MISSING_CLIENT,
    )
    access = member_view(admin, integration, db_session).access
    assert (access.state, access.reason) == (
        MemberIntegrationState.NOT_AVAILABLE,
        IntegrationStateReason.NOT_SET_UP,
    )
    with pytest.raises(OnyxError):
        start_integration_oauth(integration, admin, db_session)


def test_one_sign_in_serves_two_servers_with_the_union_of_their_scopes(
    db_session: Session, admin: User, vendor: str
) -> None:
    integration = _create(db_session, admin, _products())

    params = _sign_in(db_session, vendor, integration, admin)

    # Files' challenge scope wins over its published scopes, as the MCP spec
    # orders them, so mock.files.write is not asked for.
    assert params["scope"].split() == ["mock.mail.read", "mock.files.read"]
    assert params["client_id"] == CLIENT_ID
    oauth_client = get_oauth_client(db_session, integration.id)
    assert oauth_client is not None and oauth_client.scopes is None

    tools = _tools(db_session, integration, admin)
    assert {"Gmail__whoami", "Drive__whoami", "Drive__list_files"} <= set(tools)
    calls_before = len(_status(vendor)["tool_calls"])
    assert not _run(tools["Gmail__whoami"]).is_error
    assert not _run(tools["Drive__whoami"]).is_error
    calls = _status(vendor)["tool_calls"][calls_before:]
    assert [(call["product"], call["tool"]) for call in calls] == [
        ("mail", "whoami"),
        ("files", "whoami"),
    ]


def test_a_failed_scope_read_keeps_the_scopes_that_the_sign_in_server_asks_for(
    db_session: Session, admin: User, vendor: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def no_scopes(*_args: object, **_kwargs: object) -> list[str]:
        return []

    monkeypatch.setattr(
        "onyx.integrations.connections.discover_servers_scopes", no_scopes
    )
    integration = _create(db_session, admin, _products())

    params = _sign_in(db_session, vendor, integration, admin)

    assert params["scope"].split() == ["mock.mail.read"]


def test_a_401_from_a_product_that_is_not_the_sign_in_server_asks_to_reconnect(
    db_session: Session, admin: User, vendor: str
) -> None:
    integration = _create(db_session, admin, _products())
    _sign_in(db_session, vendor, integration, admin)
    tools = _tools(db_session, integration, admin)
    httpx.post(f"{vendor}/test/expire-access-tokens").raise_for_status()
    httpx.post(f"{vendor}/test/revoke-refresh-tokens").raise_for_status()

    assert _run(tools["Drive__whoami"]).is_error
    assert (
        _connection_status(db_session, integration, admin)
        is IntegrationConnectionStatus.NEEDS_RECONNECT
    )


def test_turning_a_product_off_keeps_the_connection_and_drops_its_tools(
    db_session: Session, admin: User, vendor: str
) -> None:
    integration = _create(db_session, admin, _products())
    _sign_in(db_session, vendor, integration, admin)
    drive = _server_id(db_session, integration, "drive")
    drive_ids = {
        action.id
        for action in list_integration_actions(integration.id, db_session)
        if action.mcp_server_id == drive
    }

    _set_products(
        db_session, admin, integration, CatalogProductInput(key="drive", enabled=False)
    )

    assert (
        _connection_status(db_session, integration, admin)
        is IntegrationConnectionStatus.CONNECTED
    )
    drive_actions = [
        action
        for action in list_integration_actions(integration.id, db_session)
        if action.mcp_server_id == drive
    ]
    assert drive_ids and {action.id for action in drive_actions} == drive_ids
    assert not any(action.available for action in drive_actions)
    keys = sorted(_actions(db_session, integration))
    assert keys and not any(key.startswith("Drive__") for key in keys)
    tools = _tools(db_session, integration, admin)
    assert "Gmail__whoami" in tools
    assert not any(key.startswith("Drive__") for key in tools)


def test_a_product_that_comes_on_gets_its_scope_through_one_reconnect(
    db_session: Session, admin: User, vendor: str
) -> None:
    products = _products()
    products[1] = CatalogProductInput(key="drive", enabled=False)
    integration = _create(db_session, admin, products)
    params = _sign_in(db_session, vendor, integration, admin)
    assert params["scope"].split() == ["mock.mail.read"]

    _set_products(
        db_session,
        admin,
        integration,
        CatalogProductInput(key="drive"),
    )

    assert (
        _connection_status(db_session, integration, admin)
        is IntegrationConnectionStatus.CONNECTED
    )
    result = _run(_tools(db_session, integration, admin)["Drive__whoami"])
    assert result.is_error
    assert (
        _connection_status(db_session, integration, admin)
        is IntegrationConnectionStatus.NEEDS_RECONNECT
    )
    view = member_view(admin, integration, db_session)
    assert view.access.reason is IntegrationStateReason.NEEDS_MORE_ACCESS

    params = _sign_in(db_session, vendor, integration, admin)
    assert params["scope"].split() == ["mock.mail.read", "mock.files.read"]
    assert not _run(_tools(db_session, integration, admin)["Drive__whoami"]).is_error


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        # A 403 insufficient_scope for a scope that no server publishes.
        ("Gmail__send_message", {"to": "a@example.com", "body": "hi"}),
        # Google's scope error in a tool result.
        ("Gmail__archive_message", {"message_id": "m1"}),
    ],
)
def test_a_scope_that_no_sign_in_asks_for_gives_an_error_and_no_reconnect(
    db_session: Session,
    admin: User,
    vendor: str,
    tool: str,
    arguments: dict[str, str],
) -> None:
    integration = _create(db_session, admin, _products())
    _sign_in(db_session, vendor, integration, admin)

    result = _run(_tools(db_session, integration, admin)[tool], **arguments)

    assert result.is_error and "does not allow" in result.content
    assert (
        _connection_status(db_session, integration, admin)
        is IntegrationConnectionStatus.CONNECTED
    )


def _declare_scopes(monkeypatch: pytest.MonkeyPatch, **scopes: tuple[str, ...]) -> None:
    """Give these products of the Google entry the scopes that their tools
    need."""
    google = integration_catalog.CATALOG[GOOGLE]
    _use_google(
        monkeypatch,
        google.model_copy(
            update={
                "products": tuple(
                    product.model_copy(
                        update={"scopes": scopes.get(product.key, product.scopes)}
                    )
                    for product in google.products
                )
            }
        ),
    )


def test_an_own_client_asks_for_exactly_the_declared_scopes_that_setup_shows(
    db_session: Session, admin: User, vendor: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Gmail, the sign-in server, publishes mock.mail.read, which it does not
    # declare.
    _declare_scopes(monkeypatch, gmail=("mock.mail.send",), drive=("mock.files.read",))
    integration = _create(db_session, admin, _products())

    params = _sign_in(db_session, vendor, integration, admin)

    assert params["scope"].split() == ["mock.mail.send", "mock.files.read"]
    assert catalog_sign_in_scopes(admin, GOOGLE, ["gmail", "drive"]) == [
        "mock.mail.send",
        "mock.files.read",
    ]


def test_a_declared_scope_that_the_grant_lacks_asks_for_one_reconnect(
    db_session: Session, admin: User, vendor: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _declare_scopes(monkeypatch, gmail=("mock.mail.read",), drive=("mock.files.read",))
    integration = _create(db_session, admin, _products())
    params = _sign_in(db_session, vendor, integration, admin)
    assert params["scope"].split() == ["mock.mail.read", "mock.files.read"]
    _declare_scopes(monkeypatch, gmail=("mock.mail.read", SEND_SCOPE))

    result = _run(
        _tools(db_session, integration, admin)["Gmail__send_message"],
        to="a@example.com",
        body="hi",
    )

    assert result.is_error
    assert (
        _connection_status(db_session, integration, admin)
        is IntegrationConnectionStatus.NEEDS_RECONNECT
    )
    params = _sign_in(db_session, vendor, integration, admin)
    assert params["scope"].split() == ["mock.mail.read", SEND_SCOPE, "mock.files.read"]
    result = _run(
        _tools(db_session, integration, admin)["Gmail__send_message"],
        to="a@example.com",
        body="hi",
    )
    assert not result.is_error


def test_a_product_that_comes_on_loads_the_tools_it_can_with_no_sign_in(
    db_session: Session,
    admin: User,
    vendor: str,  # noqa: ARG001 - the vendor's catalog
) -> None:
    products = _products()
    products[0] = CatalogProductInput(key="gmail", enabled=False)
    # Drive lists its tools only after a sign-in.
    integration = _create(db_session, admin, products)

    _set_products(
        db_session,
        admin,
        integration,
        CatalogProductInput(key="gmail"),
    )

    keys = _actions(db_session, integration)
    assert "Gmail__whoami" in keys and not any(k.startswith("Drive__") for k in keys)
    config = admin_detail(admin, integration, db_session).config
    assert isinstance(config, McpServerConfigView)
    reasons = {product.key: product.reason for product in config.products}
    assert reasons["gmail"] is None
    assert reasons["drive"] is IntegrationStateReason.TOOLS_NOT_LOADED


def test_onyx_client_is_never_stored_and_signs_in_only_where_allowed(
    db_session: Session, admin: User, vendor: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _onyx_google(monkeypatch, vendor)

    integration = _create(db_session, admin, None, oauth_client=ONYX_CLIENT)

    oauth_client = get_oauth_client(db_session, integration.id)
    assert oauth_client is not None and oauth_client.client_id is None
    assert oauth_client.client_secret is None
    enabled = _product_keys(
        [s for s in list_mcp_servers(integration.id, db_session) if s.enabled]
    )
    assert enabled == ["gmail"]
    with pytest.raises(OnyxError):
        _set_products(db_session, admin, integration, CatalogProductInput(key="drive"))
    db_session.rollback()

    params = _sign_in(db_session, vendor, integration, admin)
    assert (params["client_id"], params["scope"]) == (CLIENT_ID, "mock.mail.read")
    tools = _tools(db_session, integration, admin)
    assert not _run(tools["Gmail__whoami"]).is_error
    # A scope that Onyx's client is not approved for: no reconnect loop.
    result = _run(tools["Gmail__send_message"], to="a@example.com", body="hi")
    assert result.is_error
    assert (
        _connection_status(db_session, integration, admin)
        is IntegrationConnectionStatus.CONNECTED
    )

    delete_integrations(db_session, [integration.id])
    own = _create(
        db_session,
        admin,
        _products(),
        oauth_client=OAuthClientInput(
            provider_mode=IntegrationOAuthProviderMode.DISCOVERY,
            client_id="tenant-client",
            client_secret="tenant-secret",
        ),
    )
    assert _product_keys(
        [s for s in list_mcp_servers(own.id, db_session) if s.enabled]
    ) == ["gmail", "drive"]


def test_onyx_client_never_goes_to_another_authorization_server(
    db_session: Session, admin: User, vendor: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _onyx_google(monkeypatch, vendor)
    integration = _create(db_session, admin, None, oauth_client=ONYX_CLIENT)
    _use_google(
        monkeypatch,
        integration_catalog.CATALOG[GOOGLE].model_copy(
            update={"authorization_server": "https://accounts.example.com"}
        ),
    )
    requests_before = len(_status(vendor)["authorize_requests"])

    with pytest.raises(OnyxError):
        start_integration_oauth(integration, admin, db_session)
    assert len(_status(vendor)["authorize_requests"]) == requests_before


def _add_from_catalog(
    db_session: Session,
    user: User,
    key: str,
    state: IntegrationAvailability | None = None,
) -> Integration:
    integration = create_integration__no_commit(
        user,
        IntegrationCreate(
            state=state,
            name=f"probe-{uuid4().hex[:6]}",
            auth_mode=IntegrationAuthMode.INDIVIDUAL,
            auth_method=IntegrationAuthMethod.OAUTH2,
            config=McpServerConfigInput(catalog_key=key),
        ),
        db_session,
    )
    db_session.commit()
    return integration


def _catalog_view(user: User, key: str) -> CatalogIntegrationView:
    (found,) = [v for v in catalog_views(user) if v.key == key]
    return found


@pytest.mark.usefixtures("enable_ee")
def test_each_manager_can_set_up_each_catalog_entry(
    db_session: Session, admin: User, make_test_user: MakeTestUser
) -> None:
    member = make_test_user("catalog-member")
    member.effective_permissions = [Permission.BASIC_ACCESS.value]
    scoped = make_test_user("catalog-scoped")
    scoped.effective_permissions = [Permission.BASIC_ACCESS.value]
    scoped.is_group_manager = True
    db_session.commit()
    key = "linear"

    assert not _catalog_view(member, key).can_set_up
    assert _catalog_view(scoped, key).can_set_up
    assert _catalog_view(admin, key).can_set_up
    assert _catalog_view(scoped, GOOGLE).can_set_up
    added = _add_from_catalog(db_session, admin, key, IntegrationAvailability.OFF)
    try:
        # A setup does not use up the entry.
        assert _catalog_view(admin, key).can_set_up
        assert _catalog_view(scoped, key).can_set_up
    finally:
        db_session.rollback()
        delete_integrations(db_session, [added.id])


def test_a_creator_sets_up_only_entries_that_need_no_organization_client(
    db_session: Session,
    make_test_user: MakeTestUser,
    vendor: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    creator = make_test_user("catalog-creator")
    assert has_global_permission(creator, Permission.CREATE_INTEGRATIONS)
    assert not has_global_permission(creator, Permission.MANAGE_ACTIONS)

    assert _catalog_view(creator, "linear").can_set_up
    assert _catalog_view(creator, "linear").can_set_up_personally
    # Self-hosted Google needs an OAuth app that an admin registers.
    assert not _catalog_view(creator, GOOGLE).can_set_up
    with pytest.raises(OnyxError) as error:
        member_api.create_own_integration(
            _own_catalog_create(GOOGLE), creator, db_session
        )
    assert error.value.error_code is OnyxErrorCode.INSUFFICIENT_PERMISSIONS

    # Onyx's own client signs in with no app of the organization.
    _onyx_google(monkeypatch, vendor)
    assert _catalog_view(creator, GOOGLE).can_set_up
    assert _catalog_view(creator, GOOGLE).can_set_up_personally


def test_a_manager_sets_up_personally_only_what_a_creator_can(
    db_session: Session, admin: User
) -> None:
    # The admin sets up self-hosted Google for the organization only.
    google = _catalog_view(admin, GOOGLE)
    assert google.can_set_up
    assert not google.can_set_up_personally
    with pytest.raises(OnyxError) as error:
        member_api.create_own_integration(
            _own_catalog_create(GOOGLE), admin, db_session
        )
    assert error.value.error_code is OnyxErrorCode.INSUFFICIENT_PERMISSIONS

    assert _catalog_view(admin, "linear").can_set_up_personally
    with patch.object(member_api.admin_api, "load_unloaded_mcp_actions"):
        detail = member_api.create_own_integration(
            _own_catalog_create("linear"), admin, db_session
        )
    try:
        integration = db_session.get(Integration, detail.id)
        assert integration is not None
        assert integration.owner_user_id == admin.id
        # Private to its creator; a manager keeps the private-network
        # allowance, so it is not member-private.
        assert integration.installation_policy is PluginInstallationPolicy.NOT_AVAILABLE
        assert not is_member_private(integration, db_session)
    finally:
        delete_integrations(db_session, [detail.id])


def _own_catalog_create(
    key: str, auth_mode: IntegrationAuthMode = IntegrationAuthMode.INDIVIDUAL
) -> IntegrationCreate:
    return IntegrationCreate(
        name=f"own-{uuid4().hex[:6]}",
        auth_mode=auth_mode,
        auth_method=IntegrationAuthMethod.OAUTH2,
        config=McpServerConfigInput(catalog_key=key),
    )


def test_a_creator_sets_up_a_catalog_entry_private_to_them(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    creator = make_test_user("catalog-own-creator")
    other = make_test_user("catalog-own-other")

    with pytest.raises(OnyxError) as error:
        member_api.create_own_integration(
            _own_catalog_create("linear", IntegrationAuthMode.SHARED),
            creator,
            db_session,
        )
    assert error.value.error_code is OnyxErrorCode.INVALID_INPUT

    # No sign-in yet, so nothing to load from the vendor.
    with patch.object(member_api.admin_api, "load_unloaded_mcp_actions"):
        detail = member_api.create_own_integration(
            _own_catalog_create("linear"), creator, db_session
        )
    try:
        integration = db_session.get(Integration, detail.id)
        assert integration is not None
        assert detail.catalog_key == "linear"
        assert integration.owner_user_id == creator.id
        assert integration.installation_policy is (
            PluginInstallationPolicy.NOT_AVAILABLE
        )
        assert is_member_private(integration, db_session)
        assert member_view(creator, integration, db_session).catalog_key == "linear"
        with pytest.raises(OnyxError):
            get_member_integration(other, integration.id, db_session)
    finally:
        delete_integrations(db_session, [detail.id])


def test_a_catalog_entry_can_be_set_up_many_times(
    db_session: Session, admin: User, make_test_user: MakeTestUser
) -> None:
    member = make_test_user("catalog-many-member")
    key = "linear"

    first = _add_from_catalog(db_session, admin, key, IntegrationAvailability.AVAILABLE)
    ids = [first.id]
    try:
        second = _add_from_catalog(
            db_session, admin, key, IntegrationAvailability.AVAILABLE
        )
        ids.append(second.id)
        assert first.id != second.id
        admin_rows = {
            view.id: view.catalog_key
            for view in list_admin_integrations(admin, db_session)
        }
        assert (admin_rows[first.id], admin_rows[second.id]) == (key, key)
        assert member_view(member, first, db_session).catalog_key == key
        assert member_view(member, second, db_session).catalog_key == key
    finally:
        db_session.rollback()
        delete_integrations(db_session, ids)


def test_connect_turns_a_catalog_integration_on_and_disconnect_turns_it_off(
    db_session: Session, admin: User, vendor: str, make_test_user: MakeTestUser
) -> None:
    member = make_test_user("catalog-connect-member")
    integration = _create(
        db_session, admin, _products(), policy=IntegrationAvailability.AVAILABLE
    )
    view = member_view(member, integration, db_session)
    # The product list is the truth of a catalog integration: it has no one
    # server URL.
    assert view.server_url is None
    assert (view.access.state, view.access.user_enabled) == (
        MemberIntegrationState.NOT_CONNECTED,
        False,
    )

    _sign_in(db_session, vendor, integration, member)

    access = member_view(member, integration, db_session).access
    assert (access.state, access.user_enabled) == (
        MemberIntegrationState.CONNECTED,
        True,
    )
    set_member_on__no_commit(member.id, integration, False, db_session)
    db_session.commit()
    access = member_view(member, integration, db_session).access
    assert (access.state, access.reason) == (
        MemberIntegrationState.NOT_CONNECTED,
        IntegrationStateReason.TURNED_OFF,
    )
    assert get_connection(db_session, integration.id, member.id) is None


def test_admin_states_and_the_required_flag(
    db_session: Session, admin: User, vendor: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _onyx_google(monkeypatch, vendor)
    required = _create(
        db_session,
        admin,
        None,
        oauth_client=ONYX_CLIENT,
        policy=IntegrationAvailability.REQUIRED,
    )
    off_one = _add_from_catalog(
        db_session, admin, "linear", IntegrationAvailability.OFF
    )

    def states() -> dict[
        int, tuple[IntegrationAvailability, IntegrationStateReason | None]
    ]:
        return {
            view.id: (view.state, view.setup_reason)
            for view in list_admin_integrations(admin, db_session)
        }

    assert states()[required.id] == (IntegrationAvailability.REQUIRED, None)
    assert states()[off_one.id] == (IntegrationAvailability.OFF, None)
    assert member_view(admin, required, db_session).access.required

    # A product that the catalog later takes off Onyx's own client, which
    # still serves another product.
    google = integration_catalog.CATALOG[GOOGLE]
    _use_google(
        monkeypatch,
        google.model_copy(
            update={
                "products": tuple(
                    product.model_copy(update={"onyx_client": product.key == "docs"})
                    if product.key in ("gmail", "docs")
                    else product
                    for product in google.products
                )
            }
        ),
    )
    assert states()[required.id] == (
        IntegrationAvailability.REQUIRED,
        IntegrationStateReason.NEEDS_OWN_CLIENT,
    )
    # While its setup needs a client, it goes to no more people, and a lower
    # setting saves.
    with pytest.raises(OnyxError, match="Finish the setup"):
        set_availability__no_commit(
            admin,
            required,
            IntegrationAvailabilityUpdate(
                state=IntegrationAvailability.REQUIRED, added_user_ids=[admin.id]
            ),
            db_session,
        )
    db_session.rollback()
    set_availability__no_commit(
        admin,
        required,
        IntegrationAvailabilityUpdate(state=IntegrationAvailability.AVAILABLE),
        db_session,
    )
    db_session.commit()
    assert states()[required.id] == (
        IntegrationAvailability.AVAILABLE,
        IntegrationStateReason.NEEDS_OWN_CLIENT,
    )


def test_onyx_client_is_withheld_from_a_server_off_the_catalog_host(
    db_session: Session, admin: User, vendor: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _onyx_google(monkeypatch, vendor)
    integration = _create(db_session, admin, None, oauth_client=ONYX_CLIENT)
    storage = IntegrationTokenStorage(integration.id, admin.id)
    client = asyncio.run(storage.get_client_info())
    assert client is not None and client.client_id == CLIENT_ID

    (gmail,) = [s for s in list_mcp_servers(integration.id, db_session) if s.enabled]
    gmail.server_url = gmail.server_url.replace("127.0.0.1", "localhost")
    db_session.commit()

    assert asyncio.run(storage.get_client_info()) is None


def test_a_product_that_the_catalog_dropped_gets_no_onyx_client(
    db_session: Session, admin: User, vendor: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _onyx_google(monkeypatch, vendor)
    integration = _create(db_session, admin, None, oauth_client=ONYX_CLIENT)
    storage = IntegrationTokenStorage(integration.id, admin.id)
    assert asyncio.run(storage.get_client_info()) is not None
    google = integration_catalog.CATALOG[GOOGLE]

    _use_google(
        monkeypatch,
        google.model_copy(
            update={"products": tuple(p for p in google.products if p.key != "gmail")}
        ),
    )

    # Its server is no catalog product now, so the integration is custom.
    assert admin_detail(admin, integration, db_session).catalog_key is None
    assert asyncio.run(storage.get_client_info()) is None


def test_onyx_client_serves_only_an_integration_whose_admin_picked_it(
    db_session: Session, admin: User, vendor: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _onyx_google(monkeypatch, vendor)
    # A discovery client with no client ID of its own registers one; Onyx's
    # client is never its fallback.
    integration = _create(
        db_session,
        admin,
        [
            CatalogProductInput(key="gmail"),
            CatalogProductInput(key="drive"),
        ],
        oauth_client=OAuthClientInput(
            provider_mode=IntegrationOAuthProviderMode.DISCOVERY
        ),
    )
    storage = IntegrationTokenStorage(integration.id, admin.id)
    assert asyncio.run(storage.get_client_info()) is None
    config = admin_detail(admin, integration, db_session).config
    assert isinstance(config, McpServerConfigView) and not config.uses_onyx_client
    (view,) = [
        v for v in list_admin_integrations(admin, db_session) if v.id == integration.id
    ]
    assert view.setup_reason is IntegrationStateReason.MISSING_CLIENT

    _set_products(
        db_session, admin, integration, CatalogProductInput(key="drive", enabled=False)
    )
    update_integration__no_commit(
        admin, integration.id, IntegrationUpdate(oauth_client=ONYX_CLIENT), db_session
    )
    db_session.commit()

    client = asyncio.run(storage.get_client_info())
    assert client is not None and client.client_id == CLIENT_ID
    config = admin_detail(admin, integration, db_session).config
    assert isinstance(config, McpServerConfigView) and config.uses_onyx_client


def test_onyx_client_serves_only_the_products_that_it_can(
    db_session: Session, admin: User, vendor: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _onyx_google(monkeypatch, vendor)

    def add(url: str) -> Integration:
        integration = create_integration__no_commit(
            admin,
            IntegrationCreate(
                name=f"by-url-{uuid4().hex[:6]}",
                auth_mode=IntegrationAuthMode.INDIVIDUAL,
                auth_method=IntegrationAuthMethod.OAUTH2,
                oauth_client=ONYX_CLIENT,
                config=McpServerConfigInput(server_url=url),
            ),
            db_session,
        )
        db_session.commit()
        return integration

    # Added by URL, Drive is the catalog's Drive, which Onyx's client cannot use.
    with pytest.raises(OnyxError):
        add(f"{vendor}/files/mcp")
    db_session.rollback()
    gmail = add(f"{vendor}/mail/mcp")
    storage = IntegrationTokenStorage(gmail.id, admin.id)
    assert asyncio.run(storage.get_client_info()) is not None

    # A server that moves off the catalog takes Onyx's client away.
    with pytest.raises(OnyxError):
        update_integration__no_commit(
            admin,
            gmail.id,
            IntegrationUpdate(
                config=McpServerConfigInput(server_url=f"{vendor}/other/mcp")
            ),
            db_session,
        )
    db_session.rollback()

    # A row that a direct write turned into Drive gets no Onyx client.
    (server,) = list_mcp_servers(gmail.id, db_session)
    server.server_url = f"{vendor}/files/mcp"
    db_session.commit()
    assert asyncio.run(storage.get_client_info()) is None


def test_onyx_client_is_refused_where_onyx_has_none(
    db_session: Session, admin: User, vendor: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Self-hosted: no Onyx client for the catalog entry.
    monkeypatch.setattr(integration_catalog, "MULTI_TENANT", False)
    no_client = "Onyx has no OAuth client for this integration"
    with pytest.raises(OnyxError, match=no_client):
        _create(db_session, admin, _products(), oauth_client=ONYX_CLIENT)
    db_session.rollback()
    # A custom server is no catalog product.
    with pytest.raises(OnyxError, match=no_client):
        create_integration__no_commit(
            admin,
            IntegrationCreate(
                name="Custom",
                auth_mode=IntegrationAuthMode.INDIVIDUAL,
                auth_method=IntegrationAuthMethod.OAUTH2,
                oauth_client=ONYX_CLIENT,
                config=McpServerConfigInput(server_url=f"{vendor}/other/mcp"),
            ),
            db_session,
        )
    db_session.rollback()


def test_onyx_client_signs_in_only_over_the_catalog_scheme(
    db_session: Session, admin: User, vendor: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _onyx_google(monkeypatch, vendor)
    google = integration_catalog.CATALOG[GOOGLE]
    _use_google(
        monkeypatch,
        google.model_copy(
            update={
                "products": tuple(
                    product.model_copy(
                        update={"url": product.url.replace("http://", "https://")}
                    )
                    for product in google.products
                )
            }
        ),
    )

    # The server at the catalog URL over the scheme that the catalog does not
    # name is not served by Onyx's client.
    with pytest.raises(OnyxError):
        create_integration__no_commit(
            admin,
            IntegrationCreate(
                name="Google Workspace",
                auth_mode=IntegrationAuthMode.INDIVIDUAL,
                auth_method=IntegrationAuthMethod.OAUTH2,
                oauth_client=ONYX_CLIENT,
                config=McpServerConfigInput(server_url=f"{vendor}/mail/mcp"),
            ),
            db_session,
            save_unreachable_server=True,
        )


def test_a_sign_in_loads_only_the_products_that_have_no_actions(
    db_session: Session, admin: User, vendor: str
) -> None:
    integration = _create(db_session, admin, _products())
    (whoami,) = [
        action
        for action in list_integration_actions(integration.id, db_session)
        if action.key == "whoami"
        and action.mcp_server_id == _server_id(db_session, integration, "gmail")
    ]
    # A tool that the admin's listing has and the member's may not.
    db_session.add(
        IntegrationAction(
            integration_id=integration.id,
            key="only_for_the_admin",
            source=whoami.source,
            display_name="Only for the admin",
            description=None,
            read_only=True,
            default_policy=whoami.default_policy,
            mcp_server_id=whoami.mcp_server_id,
        )
    )
    db_session.commit()

    _sign_in(db_session, vendor, integration, admin)

    keys = _actions(db_session, integration)
    assert {"Gmail__only_for_the_admin", "Drive__whoami"} <= keys


def _admin_policies(db_session: Session, integration: Integration) -> set[int | None]:
    return set(get_policy_rows(db_session, integration.id, None).admin)


def _whoami(db_session: Session, integration: Integration, product: str) -> int:
    """The action id of the whoami tool of the product's server."""
    server_id = _server_id(db_session, integration, product)
    return next(
        action.id
        for action in list_integration_actions(integration.id, db_session)
        if action.key == "whoami" and action.mcp_server_id == server_id
    )


def _block_drive_whoami(db_session: Session, integration: Integration) -> int:
    drive = _whoami(db_session, integration, "drive")
    set_policy_rows__no_commit(
        integration_id=integration.id,
        user_id=None,
        values={drive: IntegrationActionPolicyValue.BLOCKED},
        db_session=db_session,
    )
    db_session.commit()
    return drive


def test_a_refresh_keeps_the_policies_of_a_product_that_is_off(
    db_session: Session, admin: User, vendor: str
) -> None:
    integration = _create(db_session, admin, _products())
    _sign_in(db_session, vendor, integration, admin)
    drive = _block_drive_whoami(db_session, integration)
    _set_products(
        db_session, admin, integration, CatalogProductInput(key="drive", enabled=False)
    )

    refresh_actions__no_commit(admin, integration, db_session)
    db_session.commit()

    assert drive in _admin_policies(db_session, integration)


def test_a_server_url_change_keeps_the_actions_and_policies_of_a_silent_server(
    db_session: Session, admin: User, vendor: str
) -> None:
    """The server moves to a URL where no server answers: its actions become
    unavailable and keep their ids and policies until a listing confirms
    them."""
    products = _products()
    products[1] = CatalogProductInput(key="drive", enabled=False)
    # Gmail alone, so the integration has one server to move.
    integration = _create(db_session, admin, products)
    _sign_in(db_session, vendor, integration, admin)
    whoami = _whoami(db_session, integration, "gmail")
    set_policy_rows__no_commit(
        integration_id=integration.id,
        user_id=None,
        values={whoami: IntegrationActionPolicyValue.BLOCKED},
        db_session=db_session,
    )
    db_session.commit()
    ids = {action.id for action in list_integration_actions(integration.id, db_session)}

    update_integration__no_commit(
        admin,
        integration.id,
        IntegrationUpdate(
            config=McpServerConfigInput(server_url=f"{vendor}/no-such-server/mcp")
        ),
        db_session,
    )
    db_session.commit()

    actions = list_integration_actions(integration.id, db_session)
    assert {action.id for action in actions} == ids
    assert not any(action.available for action in actions)
    assert whoami in _admin_policies(db_session, integration)


def test_a_save_keeps_a_server_at_a_former_url_of_its_product(
    db_session: Session, admin: User, vendor: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The catalog moves Gmail to a new URL and lists the old one as a former
    URL: the stored server stays at the old URL, is still Gmail, and a save
    of the integration works."""
    integration = _create(db_session, admin, _products())
    google = integration_catalog.CATALOG[GOOGLE]
    _use_google(
        monkeypatch,
        google.model_copy(
            update={
                "products": tuple(
                    product.model_copy(
                        update={
                            "url": f"{vendor}/mail-v2/mcp",
                            "former_urls": (f"{vendor}/mail/mcp",),
                        }
                    )
                    if product.key == "gmail"
                    else product
                    for product in google.products
                )
            }
        ),
    )

    _set_products(
        db_session, admin, integration, CatalogProductInput(key="drive", enabled=False)
    )

    gmail = next(
        server
        for server in list_mcp_servers(integration.id, db_session)
        if server.id == _server_id(db_session, integration, "gmail")
    )
    assert gmail.server_url == f"{vendor}/mail/mcp"
    assert admin_detail(admin, integration, db_session).catalog_key == GOOGLE


def test_an_authoritative_listing_keeps_the_actions_of_a_server_it_did_not_list(
    db_session: Session,
) -> None:
    """Server A is off (or did not answer) and B answered: the listing of B
    deletes none of A's actions, which keep their ids and policies."""
    integration, server_a = make_mcp_integration(db_session, tools=("search",))
    try:
        server_b = MCPServer(
            integration_id=integration.id,
            owner="admin@example.com",
            name="b",
            server_url="https://b.example.com/mcp",
            transport=MCPTransport.STREAMABLE_HTTP,
        )
        db_session.add(server_b)
        db_session.flush()
        (search,) = list_integration_actions(integration.id, db_session)
        set_policy_rows__no_commit(
            integration_id=integration.id,
            user_id=None,
            values={search.id: IntegrationActionPolicyValue.BLOCKED},
            db_session=db_session,
        )
        mark_actions_unavailable__no_commit(
            integration.id, db_session, mcp_server_id=server_a.id
        )
        replace_integration_actions__no_commit(
            integration.id,
            [IntegrationActionSource.MCP],
            [
                IntegrationActionSpec(
                    key="search",
                    source=IntegrationActionSource.MCP,
                    display_name="Search",
                    description=None,
                    read_only=None,
                    default_policy=IntegrationActionPolicyValue.ASK,
                    mcp_server_id=server_b.id,
                )
            ],
            db_session,
            authoritative=True,
            listed_mcp_server_ids=[server_b.id],
        )
        db_session.commit()

        actions = {
            action.mcp_server_id: action
            for action in list_integration_actions(integration.id, db_session)
        }
        assert actions[server_a.id].id == search.id
        assert actions[server_a.id].available is False
        assert actions[server_b.id].available is True
        assert search.id in _admin_policies(db_session, integration)
    finally:
        delete_integrations(db_session, [integration.id])


def test_two_servers_with_a_tool_of_one_name_keep_their_own_actions_and_policies(
    db_session: Session, admin: User, vendor: str
) -> None:
    integration = _create(db_session, admin, _products())
    _sign_in(db_session, vendor, integration, admin)
    gmail = _server_id(db_session, integration, "gmail")
    drive = _server_id(db_session, integration, "drive")
    whoami = [
        action
        for action in list_integration_actions(integration.id, db_session)
        if action.key == "whoami"
    ]
    assert len(whoami) == 2
    assert {action.mcp_server_id for action in whoami} == {gmail, drive}
    gmail_whoami = _whoami(db_session, integration, "gmail")
    drive_whoami = _whoami(db_session, integration, "drive")
    set_policy_rows__no_commit(
        integration_id=integration.id,
        user_id=None,
        values={drive_whoami: IntegrationActionPolicyValue.BLOCKED},
        db_session=db_session,
    )
    db_session.commit()

    policies = resolve_action_policies(
        db_session,
        integration=integration,
        actions=whoami,
        action_ids=[action.id for action in whoami],
        user_id=admin.id,
        link_settings=ActionSettings(actions={gmail_whoami: LinkValue.ASK}),
        approval_mode=ApprovalMode.INTERACTIVE,
        chat_session_id=None,
    )
    assert policies == {
        gmail_whoami: EffectivePolicy.ASK,
        drive_whoami: EffectivePolicy.BLOCKED,
    }
    tools = _tools(db_session, integration, admin)
    assert {"Gmail__whoami", "Drive__whoami"} <= set(tools)
    assert tools["Gmail__whoami"].integration_action == IntegrationActionRef(
        integration_id=integration.id,
        action_id=gmail_whoami,
        key="whoami",
        mcp_server_id=gmail,
    )


def test_actions_and_products_name_their_mcp_server(
    db_session: Session, admin: User, vendor: str
) -> None:
    """The web finds the server of an action or a product."""
    integration = _create(db_session, admin, _products())
    _sign_in(db_session, vendor, integration, admin)
    gmail = _server_id(db_session, integration, "gmail")
    drive = _server_id(db_session, integration, "drive")

    actions = admin_actions(integration, db_session).actions
    assert {
        (action.id, action.mcp_server_id)
        for action in actions
        if action.key == "whoami"
    } == {
        (_whoami(db_session, integration, "gmail"), gmail),
        (_whoami(db_session, integration, "drive"), drive),
    }
    member = {
        action.id: action for action in member_actions(admin, integration, db_session)
    }
    assert member[_whoami(db_session, integration, "drive")].mcp_server_id == drive

    config = admin_detail(admin, integration, db_session).config
    assert isinstance(config, McpServerConfigView)
    servers = {product.key: product.mcp_server_id for product in config.products}
    assert (servers["gmail"], servers["drive"], servers["tasks"]) == (
        gmail,
        drive,
        None,
    )


def test_a_server_rename_changes_its_tool_names_and_no_reference(
    db_session: Session, admin: User, vendor: str
) -> None:
    integration = _create(db_session, admin, _products())
    _sign_in(db_session, vendor, integration, admin)
    gmail = _server_id(db_session, integration, "gmail")
    gmail_whoami = _whoami(db_session, integration, "gmail")
    set_policy_rows__no_commit(
        integration_id=integration.id,
        user_id=None,
        values={gmail_whoami: IntegrationActionPolicyValue.BLOCKED},
        db_session=db_session,
    )
    db_session.commit()
    ids = {action.id for action in list_integration_actions(integration.id, db_session)}

    (server,) = [
        s for s in list_mcp_servers(integration.id, db_session) if s.id == gmail
    ]
    server.name = "Mail"
    db_session.commit()

    assert {
        action.id for action in list_integration_actions(integration.id, db_session)
    } == ids
    assert _admin_policies(db_session, integration) == {gmail_whoami}
    tools = _tools(db_session, integration, admin)
    assert "Mail__whoami" in tools and "Gmail__whoami" not in tools
    assert tools["Mail__whoami"].integration_action == IntegrationActionRef(
        integration_id=integration.id,
        action_id=gmail_whoami,
        key="whoami",
        mcp_server_id=gmail,
    )


def test_a_catalog_integration_keeps_its_oauth_sign_in(
    db_session: Session, admin: User
) -> None:
    integration = _add_from_catalog(db_session, admin, "linear")

    with pytest.raises(OnyxError):
        update_integration__no_commit(
            admin,
            integration.id,
            IntegrationUpdate(auth_mode=IntegrationAuthMode.NONE),
            db_session,
        )
    db_session.rollback()
    assert get_oauth_client(db_session, integration.id) is not None


def test_a_new_oauth_client_keeps_the_transport(
    db_session: Session,
    admin: User,
    vendor: str,  # noqa: ARG001 - the vendor's catalog
) -> None:
    integration = create_integration__no_commit(
        admin,
        IntegrationCreate(
            name="Google Workspace",
            auth_mode=IntegrationAuthMode.INDIVIDUAL,
            auth_method=IntegrationAuthMethod.OAUTH2,
            oauth_client=MOCK_CLIENT,
            config=McpServerConfigInput(
                catalog_key=GOOGLE,
                products=_products(),
                transport=MCPTransport.SSE,
            ),
        ),
        db_session,
    )
    db_session.commit()

    update_integration__no_commit(
        admin,
        integration.id,
        IntegrationUpdate(
            oauth_client=MOCK_CLIENT.model_copy(update={"client_id": "another"})
        ),
        db_session,
    )
    db_session.commit()

    assert {s.transport for s in list_mcp_servers(integration.id, db_session)} == {
        MCPTransport.SSE
    }


def test_a_product_change_keeps_the_stored_transport(
    db_session: Session,
    admin: User,
    vendor: str,  # noqa: ARG001 - the vendor's catalog
) -> None:
    integration = create_integration__no_commit(
        admin,
        IntegrationCreate(
            name="Google Workspace",
            auth_mode=IntegrationAuthMode.INDIVIDUAL,
            auth_method=IntegrationAuthMethod.OAUTH2,
            oauth_client=MOCK_CLIENT,
            config=McpServerConfigInput(
                catalog_key=GOOGLE,
                products=_products(),
                transport=MCPTransport.SSE,
            ),
        ),
        db_session,
    )
    db_session.commit()

    _set_products(
        db_session, admin, integration, CatalogProductInput(key="drive", enabled=False)
    )

    assert {s.transport for s in list_mcp_servers(integration.id, db_session)} == {
        MCPTransport.SSE
    }


def test_a_url_edit_onto_a_catalog_product_needs_its_sign_in(
    db_session: Session, admin: User, vendor: str
) -> None:
    custom_url = f"{vendor}/no-such-server/mcp"
    integration = create_integration__no_commit(
        admin,
        IntegrationCreate(
            name=f"custom-{uuid4().hex[:6]}",
            auth_mode=IntegrationAuthMode.SHARED,
            auth_method=IntegrationAuthMethod.API_KEY,
            header_template={"Authorization": "Bearer {api_key}"},
            config=McpServerConfigInput(server_url=custom_url),
        ),
        db_session,
        save_unreachable_server=True,
    )
    db_session.commit()

    with pytest.raises(OnyxError, match="signs in with OAuth"):
        update_integration__no_commit(
            admin,
            integration.id,
            IntegrationUpdate(
                config=McpServerConfigInput(server_url=f"{vendor}/mail/mcp")
            ),
            db_session,
        )
    db_session.rollback()
    assert [s.server_url for s in list_mcp_servers(integration.id, db_session)] == [
        custom_url
    ]


def test_a_url_edit_onto_a_catalog_product_refuses_a_stored_manual_client(
    db_session: Session, admin: User, vendor: str
) -> None:
    custom_url = f"{vendor}/no-such-server/mcp"
    integration = create_integration__no_commit(
        admin,
        IntegrationCreate(
            name=f"custom-{uuid4().hex[:6]}",
            auth_mode=IntegrationAuthMode.INDIVIDUAL,
            auth_method=IntegrationAuthMethod.OAUTH2,
            oauth_client=OAuthClientInput(
                provider_mode=IntegrationOAuthProviderMode.MANUAL,
                authorization_url="https://auth.example.com/authorize",
                token_url="https://auth.example.com/token",
                client_id="client-1",
                client_secret="secret-1",
            ),
            config=McpServerConfigInput(server_url=custom_url),
        ),
        db_session,
        save_unreachable_server=True,
    )
    db_session.commit()

    with pytest.raises(OnyxError, match="publishes its OAuth settings"):
        update_integration__no_commit(
            admin,
            integration.id,
            IntegrationUpdate(
                config=McpServerConfigInput(server_url=f"{vendor}/mail/mcp")
            ),
            db_session,
        )
    db_session.rollback()
    assert [s.server_url for s in list_mcp_servers(integration.id, db_session)] == [
        custom_url
    ]


def test_a_url_edit_onto_a_catalog_product_keeps_a_stored_discovery_client(
    db_session: Session, admin: User, vendor: str
) -> None:
    integration = create_integration__no_commit(
        admin,
        IntegrationCreate(
            name=f"custom-{uuid4().hex[:6]}",
            auth_mode=IntegrationAuthMode.INDIVIDUAL,
            auth_method=IntegrationAuthMethod.OAUTH2,
            oauth_client=MOCK_CLIENT,
            config=McpServerConfigInput(server_url=f"{vendor}/no-such-server/mcp"),
        ),
        db_session,
        save_unreachable_server=True,
    )
    db_session.commit()

    update_integration__no_commit(
        admin,
        integration.id,
        IntegrationUpdate(config=McpServerConfigInput(server_url=f"{vendor}/mail/mcp")),
        db_session,
    )
    db_session.commit()

    assert [s.server_url for s in list_mcp_servers(integration.id, db_session)] == [
        f"{vendor}/mail/mcp"
    ]
    assert admin_detail(admin, integration, db_session).catalog_key == GOOGLE


def test_the_server_delete_alias_refuses_a_server_of_many(
    db_session: Session,
    admin: User,
    vendor: str,  # noqa: ARG001 - the vendor's catalog
) -> None:
    integration = _create(db_session, admin, _products())
    server_id = _server_id(db_session, integration, "gmail")

    with pytest.raises(OnyxError, match="more than one server") as error:
        mcp_api.delete_mcp_server_alias(server_id, db_session, admin)
    assert error.value.error_code is OnyxErrorCode.INVALID_INPUT
    db_session.rollback()
    assert sorted(_product_keys(list_mcp_servers(integration.id, db_session))) == [
        "drive",
        "gmail",
    ]


def test_a_new_client_id_never_takes_the_old_secret(
    db_session: Session, admin: User, vendor: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _onyx_google(monkeypatch, vendor)
    integration = _create(
        db_session,
        admin,
        [
            CatalogProductInput(key="gmail"),
            CatalogProductInput(key="drive", enabled=False),
        ],
    )

    def set_client(client_id: str | None, client_secret: str | None) -> str | None:
        update_integration__no_commit(
            admin,
            integration.id,
            IntegrationUpdate(
                oauth_client=OAuthClientInput(
                    provider_mode=IntegrationOAuthProviderMode.DISCOVERY,
                    client_id=client_id,
                    client_secret=client_secret,
                )
            ),
            db_session,
        )
        db_session.commit()
        stored = get_oauth_client(db_session, integration.id)
        assert stored is not None
        credentials = read_oauth_client(stored)
        assert credentials.client_id == client_id
        return credentials.client_secret

    # Onyx's own client, then a client of the organization's own.
    assert set_client(None, None) is None
    assert set_client("another", None) is None
    assert set_client("another", "another-secret") == "another-secret"
    assert set_client("another", None) == "another-secret"


def test_a_url_only_save_keeps_a_product_that_is_off_off(
    db_session: Session, admin: User, vendor: str
) -> None:
    """A save that sends only the server URL of a one-product integration
    keeps the product off when an admin turned it off."""
    url = f"{vendor}/files/mcp"
    integration = create_integration__no_commit(
        admin,
        IntegrationCreate(
            name=f"drive-{uuid4().hex[:6]}",
            auth_mode=IntegrationAuthMode.INDIVIDUAL,
            auth_method=IntegrationAuthMethod.OAUTH2,
            oauth_client=MOCK_CLIENT,
            config=McpServerConfigInput(server_url=url),
        ),
        db_session,
    )
    db_session.commit()
    _set_products(
        db_session, admin, integration, CatalogProductInput(key="drive", enabled=False)
    )

    update_integration__no_commit(
        admin,
        integration.id,
        IntegrationUpdate(config=McpServerConfigInput(server_url=url)),
        db_session,
    )
    db_session.commit()

    assert [s.enabled for s in list_mcp_servers(integration.id, db_session)] == [False]

    # A custom server has no product to turn on, so a move there turns it on.
    custom_url = f"{vendor}/no-such-server/mcp"
    update_integration__no_commit(
        admin,
        integration.id,
        IntegrationUpdate(config=McpServerConfigInput(server_url=custom_url)),
        db_session,
    )
    db_session.commit()

    assert [
        (s.server_url, s.enabled) for s in list_mcp_servers(integration.id, db_session)
    ] == [(custom_url, True)]


def test_a_new_token_saves_at_an_unchanged_catalog_url(
    db_session: Session, admin: User, vendor: str
) -> None:
    """An integration that already signs in with a key at a catalog URL (an
    older release allowed it) can still save a new key there."""
    integration = create_integration__no_commit(
        admin,
        IntegrationCreate(
            name=f"custom-{uuid4().hex[:6]}",
            auth_mode=IntegrationAuthMode.SHARED,
            auth_method=IntegrationAuthMethod.API_KEY,
            header_template={"Authorization": "Bearer {api_key}"},
            config=McpServerConfigInput(server_url=f"{vendor}/no-such-server/mcp"),
        ),
        db_session,
        save_unreachable_server=True,
    )
    db_session.commit()
    [server] = list_mcp_servers(integration.id, db_session)
    server.server_url = f"{vendor}/mail/mcp"
    db_session.commit()

    update_integration__no_commit(
        admin,
        integration.id,
        IntegrationUpdate(header_template={"X-Api-Key": "{api_key}"}),
        db_session,
    )
    db_session.commit()

    db_session.refresh(integration)
    assert integration.header_template == {"X-Api-Key": "{api_key}"}

    # A save that sends a null OAuth client keeps the stored sign-in.
    update_integration__no_commit(
        admin, integration.id, IntegrationUpdate(oauth_client=None), db_session
    )
    db_session.commit()
    db_session.refresh(integration)
    assert integration.auth_method is IntegrationAuthMethod.API_KEY


def test_a_url_edit_onto_a_catalog_product_with_no_client_checks_the_stored_one(
    db_session: Session, admin: User, vendor: str
) -> None:
    """A save that sends a null OAuth client keeps the stored one, so a move
    onto a catalog product checks that client."""
    custom_url = f"{vendor}/no-such-server/mcp"
    integration = create_integration__no_commit(
        admin,
        IntegrationCreate(
            name=f"custom-{uuid4().hex[:6]}",
            auth_mode=IntegrationAuthMode.INDIVIDUAL,
            auth_method=IntegrationAuthMethod.OAUTH2,
            oauth_client=OAuthClientInput(
                provider_mode=IntegrationOAuthProviderMode.MANUAL,
                authorization_url="https://auth.example.com/authorize",
                token_url="https://auth.example.com/token",
                client_id="client-1",
                client_secret="secret-1",
            ),
            config=McpServerConfigInput(server_url=custom_url),
        ),
        db_session,
        save_unreachable_server=True,
    )
    db_session.commit()

    with pytest.raises(OnyxError, match="publishes its OAuth settings"):
        update_integration__no_commit(
            admin,
            integration.id,
            IntegrationUpdate(
                oauth_client=None,
                config=McpServerConfigInput(server_url=f"{vendor}/mail/mcp"),
            ),
            db_session,
        )
    db_session.rollback()
    assert [s.server_url for s in list_mcp_servers(integration.id, db_session)] == [
        custom_url
    ]


def test_a_product_whose_tools_are_all_unavailable_shows_tools_not_loaded(
    db_session: Session, admin: User, vendor: str
) -> None:
    integration = _create(db_session, admin, _products())
    _sign_in(db_session, vendor, integration, admin)
    drive = _server_id(db_session, integration, "drive")
    mark_actions_unavailable__no_commit(integration.id, db_session, mcp_server_id=drive)
    db_session.commit()

    config = admin_detail(admin, integration, db_session).config
    assert isinstance(config, McpServerConfigView)
    reasons = {product.key: product.reason for product in config.products}
    assert reasons["drive"] is IntegrationStateReason.TOOLS_NOT_LOADED
    assert reasons["gmail"] is None


def test_a_new_sign_in_method_at_a_catalog_url_needs_the_catalog_sign_in(
    db_session: Session, admin: User
) -> None:
    integration = _add_from_catalog(db_session, admin, "linear")

    with pytest.raises(OnyxError, match="signs in with OAuth"):
        update_integration__no_commit(
            admin,
            integration.id,
            IntegrationUpdate(
                auth_method=IntegrationAuthMethod.API_KEY,
                header_template={"Authorization": "Bearer {api_key}"},
            ),
            db_session,
        )
    db_session.rollback()
    db_session.refresh(integration)
    assert integration.auth_method is IntegrationAuthMethod.OAUTH2


def test_a_url_edit_of_a_no_sign_in_server_onto_a_catalog_product_saves_a_discovery_client(
    db_session: Session, admin: User, vendor: str
) -> None:
    """A server with no sign-in that moves onto a catalog product with an
    OAuth sign-in and no client signs in with DCR or CIMD."""
    integration = create_integration__no_commit(
        admin,
        IntegrationCreate(
            name=f"custom-{uuid4().hex[:6]}",
            auth_mode=IntegrationAuthMode.NONE,
            config=McpServerConfigInput(server_url=f"{vendor}/no-such-server/mcp"),
        ),
        db_session,
        save_unreachable_server=True,
    )
    db_session.commit()

    update_integration__no_commit(
        admin,
        integration.id,
        IntegrationUpdate(
            auth_mode=IntegrationAuthMode.INDIVIDUAL,
            auth_method=IntegrationAuthMethod.OAUTH2,
            config=McpServerConfigInput(server_url=f"{vendor}/mail/mcp"),
        ),
        db_session,
    )
    db_session.commit()

    client = get_oauth_client(db_session, integration.id)
    assert client is not None
    assert client.provider_mode is IntegrationOAuthProviderMode.DISCOVERY
    assert admin_detail(admin, integration, db_session).catalog_key == GOOGLE


def test_a_product_whose_listing_has_no_tools_shows_its_tools_loaded(
    db_session: Session,
    admin: User,
    vendor: str,  # noqa: ARG001
) -> None:
    integration = _create(db_session, admin, _products())
    servers = [s.id for s in list_mcp_servers(integration.id, db_session)]
    listing = McpServerActions(actions=[], instructions=None, listed_server_ids=servers)
    with patch("onyx.integrations.service.fetch_mcp_actions", return_value=listing):
        refresh_actions__no_commit(admin, integration, db_session)
    db_session.commit()

    config = admin_detail(admin, integration, db_session).config
    assert isinstance(config, McpServerConfigView)
    reasons = {product.key: product.reason for product in config.products}
    assert (reasons["gmail"], reasons["drive"]) == (None, None)


PDF = b"%PDF-1.4 attachment\x00\xff"
CHART = b"\x89PNG chart"
# The file that the mock's download_file_content serves as f1.
DOWNLOADED = b"%PDF-1.4 mock report\x00\xff"


class _FakeVm:
    """The chat's VM: files by path in the working directory. A call that
    is not a read fails the test: no tool may start the VM to give it a
    file."""

    def __init__(self, files: dict[str, bytes]) -> None:
        self.files = dict(files)
        self.calls: list[str] = []

    def read_file(self, _ref: HarnessSandboxRef, path: str, *, max_bytes: int) -> bytes:
        self.calls.append(f"read {path}")
        if path not in self.files:
            raise SandboxFileNotFoundError(path)
        if len(self.files[path]) > max_bytes:
            raise SandboxFileTooLargeError(path)
        return self.files[path]

    def begin_turn(self, _ref: HarnessSandboxRef) -> None:
        self.calls.append("begin_turn")


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _chat_with_attachment(
    db_session: Session, user: User, content: bytes
) -> tuple[UUID, str]:
    """A chat of the user with one attached PDF; the chat ID and the
    attachment's stored file ID."""
    chat_session = create_chat_session(
        db_session=db_session, description="files", user_id=user.id, persona_id=None
    )
    file_id = get_default_file_store().save_file(
        content=BytesIO(content),
        display_name="report.pdf",
        file_origin=FileOrigin.CHAT_UPLOAD,
        file_type="application/pdf",
    )
    create_new_chat_message(
        chat_session.id,
        get_or_create_root_message(chat_session.id, db_session),
        "Send this",
        0,
        MessageType.USER,
        db_session,
        files=[{"id": file_id, "type": ChatFileType.DOC, "name": "report.pdf"}],
    )
    return chat_session.id, file_id


@pytest.fixture
def chat_with_vm(
    db_session: Session, admin: User, monkeypatch: pytest.MonkeyPatch
) -> tuple[UUID, str, _FakeVm, ToolContext]:
    """A chat of the admin with one attached PDF, and its VM with a chart.
    Returns the chat ID, the attachment's file ID, the VM and the context of
    a call in the chat."""
    chat_session_id, file_id = _chat_with_attachment(db_session, admin, PDF)
    vm = _FakeVm({"out/chart.png": CHART})
    monkeypatch.setattr(harness_factory, "get_harness_sandbox", lambda: vm)
    turn = SandboxTurn(
        tenant_id=get_current_tenant_id(),
        user_id=admin.id,
        chat_session_id=chat_session_id,
        vm_chat_files=[],
        copy_vm_chat_files=False,
        shell=SHELL_SHAPES[ToolFamily.OPENAI],
        takes_copy_generation=False,
    )
    context = ToolContext(sandbox_read_file=turn.read_vm_file)
    return chat_session_id, file_id, vm, context


def _signed_in_tools(
    db_session: Session, admin: User, vendor: str, chat_session_id: UUID
) -> dict[str, MCPTool]:
    integration = _create(db_session, admin, _products())
    _sign_in(db_session, vendor, integration, admin)
    return _tools(db_session, integration, admin, chat_session_id)


def _send(tool: MCPTool, context: ToolContext, *references: str) -> ToolResult:
    return _run(
        tool,
        context,
        to="a@example.com",
        attachments=[
            {"filename": f"file{index}", "content": reference}
            for index, reference in enumerate(references)
        ],
    )


def test_file_references_reach_the_server_as_base64(
    db_session: Session,
    admin: User,
    vendor: str,
    chat_with_vm: tuple[UUID, str, _FakeVm, ToolContext],
) -> None:
    chat_session_id, file_id, _vm, context = chat_with_vm
    tool = _signed_in_tools(db_session, admin, vendor, chat_session_id)[
        "Gmail__send_with_attachment"
    ]
    user_file = UserFile(
        id=uuid4(),
        user_id=admin.id,
        file_id=file_id,
        name="report.pdf",
        file_type="application/pdf",
    )
    db_session.add(user_file)
    db_session.commit()

    properties = cast(dict[str, Any], tool.tool_definition().parameters["properties"])
    attachment = properties["attachments"]
    assert attachment["items"]["properties"]["content"] == FILE_REFERENCE_SCHEMA
    received_before = len(_status(vendor)["received_files"])
    result = _send(tool, context, file_id, str(user_file.id), "out/chart.png")

    assert not result.is_error, result.content
    received = _status(vendor)["received_files"][received_before:]
    assert [f["sha256"] for f in received] == [
        _sha256(PDF),
        _sha256(PDF),
        _sha256(CHART),
    ]


def test_a_file_of_another_chat_or_user_is_refused_before_the_call(
    db_session: Session,
    admin: User,
    vendor: str,
    make_test_user: MakeTestUser,
    chat_with_vm: tuple[UUID, str, _FakeVm, ToolContext],
) -> None:
    chat_session_id, _file_id, _vm, context = chat_with_vm
    _other_chat, other_chat_file = _chat_with_attachment(db_session, admin, b"other")
    _their_chat, their_file = _chat_with_attachment(
        db_session, make_test_user("catalog-other"), b"theirs"
    )
    tool = _signed_in_tools(db_session, admin, vendor, chat_session_id)[
        "Gmail__send_with_attachment"
    ]
    calls_before = len(_status(vendor)["tool_calls"])

    for reference in (other_chat_file, their_file):
        result = _send(tool, context, reference)
        assert result.is_error and reference in result.content

    assert len(_status(vendor)["tool_calls"]) == calls_before


def test_a_result_file_becomes_a_tool_file_of_the_chat_without_starting_the_vm(
    db_session: Session,
    admin: User,
    vendor: str,
    chat_with_vm: tuple[UUID, str, _FakeVm, ToolContext],
) -> None:
    chat_session_id, _file_id, vm, context = chat_with_vm
    tools = _signed_in_tools(db_session, admin, vendor, chat_session_id)

    result = _run(tools["Drive__download_file_content"], context, fileId="f1")

    assert not result.is_error, result.content
    assert base64.b64encode(DOWNLOADED).decode() not in result.content
    reference = json.loads(result.content)["structured_content"]["content"]
    assert reference["filename"] == "Q3 report.pdf"
    assert reference["mime_type"] == "application/pdf"
    assert reference["size_bytes"] == len(DOWNLOADED)
    # The file joins the call's files: the chat keeps it with the answer and
    # copies it into the VM's attachments/tools/ after the step.
    assert isinstance(result.details, CustomToolCallSummary)
    assert [file.file_id for file in result.details.files or []] == [
        reference["file_id"]
    ]
    assert vm.calls == []
    assert get_default_file_store().read_file(reference["file_id"]).read() == DOWNLOADED


def test_a_chat_with_no_vm_gets_a_reference_and_sends_it_back(
    db_session: Session,
    admin: User,
    vendor: str,
    chat_with_vm: tuple[UUID, str, _FakeVm, ToolContext],
) -> None:
    chat_session_id, _file_id, _vm, _context = chat_with_vm
    tools = _signed_in_tools(db_session, admin, vendor, chat_session_id)

    result = _run(tools["Drive__download_file_content"], ToolContext(), fileId="f1")

    assert not result.is_error, result.content
    reference = json.loads(result.content)["structured_content"]["content"]
    received_before = len(_status(vendor)["received_files"])
    sent = _send(
        tools["Gmail__send_with_attachment"], ToolContext(), reference["file_id"]
    )
    assert not sent.is_error, sent.content
    (received,) = _status(vendor)["received_files"][received_before:]
    assert received["sha256"] == _sha256(DOWNLOADED)
    # The saved file is a tool output file of the chat for the chat files
    # route too.
    with get_session_with_current_tenant() as session:
        assert is_chat_output_file_of_session(
            session, reference["file_id"], chat_session_id
        )


def test_the_file_reader_reads_a_saved_result_file(
    db_session: Session,
    admin: User,
    vendor: str,
    chat_with_vm: tuple[UUID, str, _FakeVm, ToolContext],
) -> None:
    chat_session_id, _file_id, _vm, _context = chat_with_vm
    tools = _signed_in_tools(db_session, admin, vendor, chat_session_id)
    result = _run(tools["Drive__download_file_content"], ToolContext(), fileId="f2")
    file_id = json.loads(result.content)["structured_content"]["content"]["file_id"]

    reader = FileReaderTool(
        tool_id=0, user_file_ids=[], chat_file_ids=[], chat_session_id=chat_session_id
    )
    read = reader.run(
        ToolInvocation(
            call_id="read",
            arguments={"file_id": file_id},
            cancellation=CancellationSignal(),
            update=lambda _: None,
        ),
        ToolContext(),
    )

    assert isinstance(read, ToolResult)
    assert "Ship the deck on Friday." in read.content


def test_an_oversized_or_unknown_file_reference_fails_before_the_call(
    db_session: Session,
    admin: User,
    vendor: str,
    chat_with_vm: tuple[UUID, str, _FakeVm, ToolContext],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chat_session_id, file_id, _vm, context = chat_with_vm
    tool = _signed_in_tools(db_session, admin, vendor, chat_session_id)[
        "Gmail__send_with_attachment"
    ]
    calls_before = len(_status(vendor)["tool_calls"])

    monkeypatch.setattr(file_references, "MCP_FILE_MAX_BYTES", len(PDF) - 1)
    store_class = type(get_default_file_store())
    read_file = store_class.read_file
    reads: list[str] = []

    def counted_read(store: Any, read_id: str, *args: Any, **kwargs: Any) -> Any:
        reads.append(read_id)
        return read_file(store, read_id, *args, **kwargs)

    monkeypatch.setattr(store_class, "read_file", counted_read)
    oversized_chat_file = _send(tool, context, file_id)
    # The recorded size refuses the file before its content is read; with no
    # recorded size, the stored object's size does.
    record = get_filerecord_by_file_id(file_id, db_session)
    record.file_size = None
    db_session.commit()
    no_recorded_size = _send(tool, context, file_id)
    assert reads == []
    monkeypatch.setattr(file_references, "MCP_FILE_MAX_BYTES", len(PDF) + 1)
    oversized = _send(tool, context, file_id, "out/chart.png")
    unknown = _send(tool, context, "missing/file.pdf")

    assert oversized_chat_file.is_error and "at most" in oversized_chat_file.content
    assert no_recorded_size.is_error and "at most" in no_recorded_size.content
    assert oversized.is_error and "at most" in oversized.content
    assert unknown.is_error and "missing/file.pdf" in unknown.content
    assert len(_status(vendor)["tool_calls"]) == calls_before


def test_a_deleted_chat_gives_a_readable_error(
    db_session: Session,
    admin: User,
    vendor: str,
    chat_with_vm: tuple[UUID, str, _FakeVm, ToolContext],
) -> None:
    chat_session_id, file_id, _vm, context = chat_with_vm
    tool = _signed_in_tools(db_session, admin, vendor, chat_session_id)[
        "Gmail__send_with_attachment"
    ]
    delete_chat_session(admin.id, chat_session_id, db_session)
    db_session.commit()

    # A reference too long for a file ID is refused the same way, before the VM.
    for reference in (file_id, "out/" + "a" * 300 + ".png"):
        result = _send(tool, context, reference)

        assert result.is_error
        assert "This chat is deleted, so Onyx cannot read its files." in result.content
