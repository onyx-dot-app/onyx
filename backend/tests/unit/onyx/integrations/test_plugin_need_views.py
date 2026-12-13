from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from onyx.db.enums import (
    IntegrationAuthMode,
    IntegrationKind,
    PluginInstallationPolicy,
)
from onyx.db.models import Integration
from onyx.integrations.connection_models import ConnectionState, IntegrationStatus
from onyx.integrations.integration_catalog import CATALOG
from onyx.integrations.models import PluginNeedState
from onyx.integrations.plugin_needs import need_server_keys, need_views
from onyx.integrations.service import (
    link_server_url__no_commit,
    unlink_server_url__no_commit,
)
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
        mcp_servers=(
            {integration_id * 10: server_url}
            if kind is IntegrationKind.MCP and server_url is not None
            else {}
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
    assert servers.names == {(7, 70): {"linear"}, (8, 80): {"linear"}}
    assert servers.by_version == {
        version_id: {"linear": {(7, 70), (8, 80)}, "local": frozenset()}
    }


@pytest.mark.parametrize("canonical_need", [True, False])
def test_a_need_and_a_server_at_two_urls_of_one_catalog_product_match(
    canonical_need: bool,
) -> None:
    """A need at Gmail's catalog URL matches a server stored at a former
    URL of Gmail, and the reverse."""
    gmail = next(p for p in CATALOG["google_workspace"].products if p.key == "gmail")
    (former,) = gmail.former_urls
    need_url, server_url = (
        (gmail.url, former) if canonical_need else (former, gmail.url)
    )
    need = PluginNeed(name="gmail", url=need_url, transport="http")
    integration = _integration(7, IntegrationKind.MCP, server_url)

    [view] = need_views([need], [integration])
    assert (view.state, view.integration_id) == (PluginNeedState.CONNECTED, 7)
    assert need_server_keys([need], [integration]) == [("gmail", frozenset({(7, 70)}))]


def test_a_linked_url_and_a_former_url_of_its_catalog_product_are_one_link() -> None:
    gmail = next(p for p in CATALOG["google_workspace"].products if p.key == "gmail")
    (former,) = gmail.former_urls
    integration = Integration(extra_server_urls=[gmail.url])

    assert link_server_url__no_commit(integration, former) == [gmail.url]
    for url in (gmail.url, former):
        integration.extra_server_urls = [gmail.url]
        assert unlink_server_url__no_commit(integration, url) == []
    integration.extra_server_urls = [former]
    assert unlink_server_url__no_commit(integration, gmail.url) == []
