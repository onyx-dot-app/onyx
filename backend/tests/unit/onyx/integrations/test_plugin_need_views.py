from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from onyx.db.enums import (
    IntegrationAuthMode,
    IntegrationKind,
    PluginInstallationPolicy,
)
from onyx.integrations import plugin_needs
from onyx.integrations.connection_models import ConnectionState, IntegrationStatus
from onyx.integrations.integration_catalog import CATALOG
from onyx.integrations.models import IntegrationStateReason, PluginNeedState
from onyx.integrations.plugin_needs import app_need_views, need_views
from onyx.server.features.integrations.models import (
    IntegrationAccess,
    IntegrationShape,
    MemberIntegration,
    MemberIntegrationState,
)
from onyx.skills import hook_runtime
from onyx.skills.models import PluginNeed


def test_a_saved_need_url_with_a_credential_is_not_shown() -> None:
    """A version saved before the fragment rule still holds the URL."""
    need = PluginNeed(
        name="svc", url="https://mcp.example.com/mcp#token=SECRET", transport="http"
    )

    [view] = need_views([need], [])

    assert (view.url, view.url_problem, view.state) == (
        None,
        "credential",
        PluginNeedState.NOT_SUPPORTED,
    )


def _integration(
    integration_id: int,
    kind: IntegrationKind,
    server_url: str | None,
    extra_server_urls: list[str] | None = None,
) -> MemberIntegration:
    return MemberIntegration(
        id=integration_id,
        kind=kind,
        shape=(
            IntegrationShape.MCP_SERVER
            if kind is IntegrationKind.MCP
            else IntegrationShape.PRESET
        ),
        name=f"integration-{integration_id}",
        description=None,
        preset_id=None,
        auth_mode=IntegrationAuthMode.NONE,
        auth_method=None,
        credential_fields=[],
        status=IntegrationStatus(state=ConnectionState.CONNECTED, reason=None),
        access=IntegrationAccess(
            state=MemberIntegrationState.CONNECTED,
            installation_policy=PluginInstallationPolicy.AVAILABLE,
            user_choice=True,
            user_enabled=True,
            can_manage=False,
        ),
        users_can_save_always_allow=True,
        credential_values={},
        external_app_id=None,
        service_urls=[],
        server_url=server_url,
        catalog_key=None,
        extra_server_urls=extra_server_urls or [],
        mcp_server_urls=(
            [server_url]
            if kind is IntegrationKind.MCP and server_url is not None
            else []
        ),
    )


def test_a_query_in_the_plugin_url_still_matches() -> None:
    need = PluginNeed(
        name="context7",
        url="https://mcp.context7.com/mcp?client=claude-code-plugin",
        transport="http",
    )
    integration = _integration(1, IntegrationKind.MCP, "https://mcp.context7.com/mcp")

    [view] = need_views([need], [integration])

    assert (view.state, view.integration_id) == (PluginNeedState.CONNECTED, 1)


def test_a_linked_url_matches_an_app() -> None:
    need = PluginNeed(
        name="github", url="https://api.githubcopilot.com/mcp", transport="http"
    )
    app = _integration(
        2,
        IntegrationKind.API,
        None,
        extra_server_urls=["https://api.githubcopilot.com/mcp"],
    )

    [view] = need_views([need], [app])

    assert (view.state, view.integration_id) == (PluginNeedState.CONNECTED, 2)


def test_two_integrations_with_one_url_use_the_one_closest_to_usable() -> None:
    need = PluginNeed(name="tickets", url="https://tickets.test/mcp", transport="http")
    off = _integration(1, IntegrationKind.MCP, "https://tickets.test/mcp")
    off = off.model_copy(
        update={
            "access": off.access.model_copy(
                update={"state": MemberIntegrationState.NOT_CONNECTED}
            )
        }
    )
    on = _integration(2, IntegrationKind.MCP, "https://tickets.test/mcp/")

    [view] = need_views([need], [off, on])

    assert (view.state, view.integration_id) == (PluginNeedState.CONNECTED, 2)


def test_of_two_integrations_that_are_off_the_one_with_a_sign_in_wins() -> None:
    need = PluginNeed(name="tickets", url="https://tickets.test/mcp", transport="http")
    needs_sign_in, off = (
        integration.model_copy(
            update={
                "access": integration.access.model_copy(
                    update={"state": MemberIntegrationState.NOT_CONNECTED}
                ),
                "status": IntegrationStatus(state=state, reason=None),
            }
        )
        for integration, state in (
            (
                _integration(1, IntegrationKind.MCP, "https://tickets.test/mcp"),
                ConnectionState.NEEDS_RECONNECT,
            ),
            (
                _integration(2, IntegrationKind.MCP, "https://tickets.test/mcp"),
                ConnectionState.CONNECTED,
            ),
        )
    )

    [view] = need_views([need], [needs_sign_in, off])

    assert (view.state, view.integration_id) == (PluginNeedState.NOT_CONNECTED, 2)


def test_every_integration_that_shares_a_need_url_gets_its_server_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Chat can use either integration, so a hook that names the server
    must match the tools of both."""
    need = PluginNeed(name="linear", url="https://mcp.linear.app/mcp", transport="http")
    unsupported = PluginNeed(name="local", url=None, transport="stdio")
    integrations = [
        _integration(7, IntegrationKind.MCP, "https://mcp.linear.app/mcp"),
        _integration(8, IntegrationKind.MCP, "https://mcp.linear.app/mcp"),
        _integration(9, IntegrationKind.MCP, "https://mcp.other.app/mcp"),
    ]
    version_id = uuid4()
    monkeypatch.setattr(
        hook_runtime,
        "get_versions_needs",
        lambda versions, db_session: {version_id: [need, unsupported]},  # noqa: ARG005
    )
    monkeypatch.setattr(
        hook_runtime,
        "integrations_for_needs",
        lambda user, db_session: integrations,  # noqa: ARG005
    )
    hook = MagicMock(version_id=version_id)

    servers = hook_runtime.plugin_servers(MagicMock(), MagicMock(), [hook])
    assert servers.names == {7: {"linear"}, 8: {"linear"}}
    assert servers.by_version == {version_id: {"linear": {7, 8}, "local": frozenset()}}


def test_the_servers_of_one_integration_are_one_view() -> None:
    """An app such as Google Workspace has a server for each product and one
    sign-in, so the user sees one row for it, with the user's state."""
    integration = _integration(7, IntegrationKind.MCP, "https://mail.example.com/mcp")
    integration = integration.model_copy(
        update={
            "mcp_server_urls": [
                "https://mail.example.com/mcp",
                "https://files.example.com/mcp",
            ]
        }
    )
    needs = [
        PluginNeed(name="mail", url="https://mail.example.com/mcp", transport="http"),
        PluginNeed(name="files", url="https://files.example.com/mcp", transport="http"),
        PluginNeed(name="other", url="https://other.example.com/mcp", transport="http"),
    ]

    views = app_need_views(needs, [integration], can_set_up=True)

    assert [
        (view.name, view.integration_id, view.state, view.reason, view.can_set_up)
        for view in views
    ] == [
        ("integration-7", 7, PluginNeedState.CONNECTED, None, False),
        (
            "other",
            None,
            PluginNeedState.NOT_AVAILABLE,
            IntegrationStateReason.NOT_SET_UP,
            True,
        ),
    ]
    # The hooks map each server name of a plugin to its integration.
    assert [view.name for view in need_views(needs, [integration])] == [
        "mail",
        "files",
        "other",
    ]


def test_a_need_on_a_product_that_is_off_joins_its_integration() -> None:
    integration = _integration(7, IntegrationKind.MCP, "https://mail.example.com/mcp")
    integration = integration.model_copy(
        update={"off_server_urls": ["https://files.example.com/mcp"]}
    )
    needs = [
        PluginNeed(name="mail", url="https://mail.example.com/mcp", transport="http"),
        PluginNeed(name="files", url="https://files.example.com/mcp", transport="http"),
    ]

    [view] = app_need_views(needs, [integration], can_set_up=False)

    assert (view.integration_id, view.state, view.reason) == (
        7,
        PluginNeedState.CONNECTED,
        IntegrationStateReason.PRODUCT_OFF,
    )


def test_the_servers_of_an_app_that_no_one_added_are_one_view() -> None:
    app = CATALOG["google_workspace"]
    needs = [
        PluginNeed(name=product.key, url=product.url, transport="http")
        for product in app.products[:2]
    ]

    [member] = app_need_views(needs, [], can_set_up=False)
    [manager] = app_need_views(needs, [], can_set_up=True)

    assert (member.name, member.mcp_app, member.state, member.reason) == (
        app.name,
        app.key,
        PluginNeedState.NOT_AVAILABLE,
        IntegrationStateReason.NOT_SET_UP,
    )
    assert (member.can_set_up, manager.can_set_up) == (False, True)


def test_an_app_that_registers_its_own_client_still_needs_an_admin_setup() -> None:
    app = CATALOG["linear"]
    need = PluginNeed(name="linear", url=app.products[0].url, transport="http")

    [view] = app_need_views([need], [], can_set_up=False)

    assert (view.mcp_app, view.state, view.reason) == (
        "linear",
        PluginNeedState.NOT_AVAILABLE,
        IntegrationStateReason.NOT_SET_UP,
    )


def test_a_local_server_is_not_available_and_no_one_sets_it_up() -> None:
    need = PluginNeed(name="local", url=None, transport="stdio")

    [view] = app_need_views([need], [], can_set_up=True)

    assert (view.state, view.reason, view.can_set_up) == (
        PluginNeedState.NOT_AVAILABLE,
        IntegrationStateReason.NOT_SUPPORTED,
        False,
    )


def test_an_integration_lists_the_installed_plugins_that_need_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    linear = _integration(1, IntegrationKind.MCP, "https://mcp.linear.app/mcp")
    other = _integration(2, IntegrationKind.MCP, "https://other.example.com/mcp")
    installed, uninstalled = uuid4(), uuid4()
    states = [
        MagicMock(enabled=True, version_id=installed, plugin_name="tracker"),
        MagicMock(enabled=False, version_id=uninstalled, plugin_name="old"),
    ]
    needs = {
        version: [
            PluginNeed(
                name="linear", url="https://mcp.linear.app/mcp", transport="http"
            )
        ]
        for version in (installed, uninstalled)
    }
    monkeypatch.setattr(
        plugin_needs, "load_user_plugin_states", lambda *_args, **_kwargs: states
    )
    monkeypatch.setattr(
        plugin_needs,
        "get_versions_needs",
        lambda versions, _db_session: {version: needs[version] for version in versions},
    )

    views = plugin_needs.with_plugin_users(
        MagicMock(id=uuid4()), [linear, other], MagicMock()
    )

    # An uninstalled plugin does not hold the integration.
    assert [view.used_by_plugins for view in views] == [["tracker"], []]
