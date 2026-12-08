from onyx.db.enums import (
    IntegrationAuthMode,
    IntegrationKind,
    PluginInstallationPolicy,
)
from onyx.integrations.connection_models import ConnectionState, IntegrationStatus
from onyx.integrations.models import PluginNeedState
from onyx.integrations.plugin_needs import need_views
from onyx.server.features.integrations.models import (
    IntegrationAccess,
    IntegrationShape,
    MemberIntegration,
    MemberIntegrationState,
)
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
            state=MemberIntegrationState.ON,
            installation_policy=PluginInstallationPolicy.AVAILABLE,
            user_choice=True,
            user_enabled=True,
            owner_email=None,
            is_owner=False,
            can_manage=False,
            shared_with_everyone=True,
        ),
        users_can_save_always_allow=True,
        credential_values={},
        external_app_id=None,
        service_urls=[],
        mcp_server_id=None,
        server_url=server_url,
        extra_server_urls=extra_server_urls or [],
    )


def test_a_query_in_the_plugin_url_still_matches() -> None:
    need = PluginNeed(
        name="context7",
        url="https://mcp.context7.com/mcp?client=claude-code-plugin",
        transport="http",
    )
    integration = _integration(1, IntegrationKind.MCP, "https://mcp.context7.com/mcp")

    [view] = need_views([need], [integration])

    assert (view.state, view.integration_id) == (PluginNeedState.ON, 1)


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

    assert (view.state, view.integration_id) == (PluginNeedState.ON, 2)


def test_two_integrations_with_one_url_use_the_one_closest_to_usable() -> None:
    need = PluginNeed(name="tickets", url="https://tickets.test/mcp", transport="http")
    off = _integration(1, IntegrationKind.MCP, "https://tickets.test/mcp")
    off = off.model_copy(
        update={
            "access": off.access.model_copy(
                update={"state": MemberIntegrationState.TURN_ON}
            )
        }
    )
    on = _integration(2, IntegrationKind.MCP, "https://tickets.test/mcp/")

    [view] = need_views([need], [off, on])

    assert (view.state, view.integration_id) == (PluginNeedState.ON, 2)
