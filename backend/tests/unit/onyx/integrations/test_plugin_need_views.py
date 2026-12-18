from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from onyx.db.enums import (
    IntegrationAuthMode,
    IntegrationKind,
    PluginInstallationPolicy,
)
from onyx.db.models import Integration, MCPServer
from onyx.integrations import plugin_needs, service
from onyx.integrations.connection_models import ConnectionState, IntegrationStatus
from onyx.integrations.integration_catalog import CATALOG
from onyx.integrations.models import (
    IntegrationStateReason,
    PluginNeedState,
    PluginNeedView,
)
from onyx.integrations.plugin_needs import (
    member_need_views,
    need_counts,
    need_server_keys,
    need_views,
)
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
            else IntegrationShape.OPENAPI
        ),
        name=f"integration-{integration_id}",
        description=None,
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
        "list_member_integrations",
        lambda user, db_session, each_integration: integrations,  # noqa: ARG005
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


def test_the_servers_of_one_integration_are_one_view() -> None:
    """An integration from the catalog, such as Google Workspace, has a server
    for each product and one sign-in, so the user sees one row for it, with the user's state."""
    integration = _integration(7, IntegrationKind.MCP, "https://mail.example.com/mcp")
    integration = integration.model_copy(
        update={
            "mcp_servers": {
                70: "https://mail.example.com/mcp",
                71: "https://files.example.com/mcp",
            }
        }
    )
    needs = [
        PluginNeed(name="mail", url="https://mail.example.com/mcp", transport="http"),
        PluginNeed(name="files", url="https://files.example.com/mcp", transport="http"),
        PluginNeed(name="other", url="https://other.example.com/mcp", transport="http"),
    ]

    views = member_need_views(needs, [integration], can_set_up=True)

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

    [view] = member_need_views(needs, [integration], can_set_up=False)

    assert (view.integration_id, view.state, view.reason) == (
        7,
        PluginNeedState.CONNECTED,
        IntegrationStateReason.PRODUCT_OFF,
    )


def test_a_product_that_was_never_on_is_off_in_its_integration() -> None:
    """An admin can set up a catalog entry with a product unchecked: that product has no
    server row, and a plugin that needs it still finds the integration."""
    entry = CATALOG["google_workspace"]
    on_product, off_product = entry.products[:2]
    on_servers, off_urls = service._match_urls(
        [MCPServer(id=70, server_url=on_product.url, enabled=True)]
    )
    integration = _integration(7, IntegrationKind.MCP, None).model_copy(
        update={"mcp_servers": on_servers, "off_server_urls": off_urls}
    )
    need = PluginNeed(name=off_product.key, url=off_product.url, transport="http")

    [view] = member_need_views([need], [integration], can_set_up=True)

    assert (view.integration_id, view.catalog_key, view.reason) == (
        7,
        None,
        IntegrationStateReason.PRODUCT_OFF,
    )


def _mail_and_files(off: list[str]) -> list[PluginNeedView]:
    integration = _integration(7, IntegrationKind.MCP, None).model_copy(
        update={
            "mcp_servers": {
                server_id: url
                for server_id, url in [
                    (70, "https://mail.example.com/mcp"),
                    (71, "https://files.example.com/mcp"),
                ]
                if url not in off
            },
            "off_server_urls": off,
        }
    )
    needs = [
        PluginNeed(name="mail", url="https://mail.example.com/mcp", transport="http"),
        PluginNeed(name="files", url="https://files.example.com/mcp", transport="http"),
    ]
    return member_need_views(needs, [integration], can_set_up=False)


def test_a_need_on_a_product_that_is_off_is_not_met() -> None:
    off = _mail_and_files(["https://files.example.com/mcp"])
    on = _mail_and_files([])

    assert (need_counts(off).available_count, need_counts(off).needed_count) == (
        0,
        1,
    )
    assert (need_counts(on).available_count, need_counts(on).needed_count) == (1, 1)


def test_the_chat_names_an_integration_whose_needed_product_is_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    views = {
        uuid4(): _mail_and_files(["https://files.example.com/mcp"]),
        uuid4(): _mail_and_files([]),
    }
    monkeypatch.setattr(
        plugin_needs, "needs_of_versions", lambda *_args, **_kwargs: views
    )

    names = plugin_needs.unavailable_need_names(MagicMock(), views, MagicMock())

    assert names == ["integration-7"]


def test_the_servers_of_a_catalog_entry_that_no_one_set_up_are_one_view() -> None:
    entry = CATALOG["google_workspace"]
    needs = [
        PluginNeed(name=product.key, url=product.url, transport="http")
        for product in entry.products[:2]
    ]

    [member] = member_need_views(needs, [], can_set_up=False)
    [manager] = member_need_views(needs, [], can_set_up=True)

    assert (member.name, member.catalog_key, member.state, member.reason) == (
        entry.name,
        entry.key,
        PluginNeedState.NOT_AVAILABLE,
        IntegrationStateReason.NOT_SET_UP,
    )
    assert (member.can_set_up, manager.can_set_up) == (False, True)


def test_a_catalog_entry_that_registers_its_own_client_needs_an_admin_setup() -> None:
    entry = CATALOG["linear"]
    need = PluginNeed(name="linear", url=entry.products[0].url, transport="http")

    [view] = member_need_views([need], [], can_set_up=False)

    assert (view.catalog_key, view.state, view.reason) == (
        "linear",
        PluginNeedState.NOT_AVAILABLE,
        IntegrationStateReason.NOT_SET_UP,
    )


def test_a_member_who_adds_their_own_sets_up_only_a_catalog_entry_that_works_personally() -> (
    None
):
    linear = CATALOG["linear"]
    google = CATALOG["google_workspace"]
    needs = [
        PluginNeed(name="linear", url=linear.products[0].url, transport="http"),
        PluginNeed(name="gmail", url=google.products[0].url, transport="http"),
    ]

    views = member_need_views(needs, [], can_set_up=False, can_add_own=True)

    # Google Workspace needs an OAuth client that an admin registers.
    assert {view.catalog_key: view.can_set_up for view in views} == {
        "linear": True,
        "google_workspace": False,
    }


def test_a_manager_who_adds_their_own_connects_personally_only_an_entry_that_works_personally() -> (
    None
):
    linear = CATALOG["linear"]
    google = CATALOG["google_workspace"]
    needs = [
        PluginNeed(name="linear", url=linear.products[0].url, transport="http"),
        PluginNeed(name="gmail", url=google.products[0].url, transport="http"),
    ]

    views = member_need_views(needs, [], can_set_up=True, can_add_own=True)

    assert {
        view.catalog_key: (view.can_set_up, view.can_set_up_personally)
        for view in views
    } == {"linear": (True, True), "google_workspace": (True, False)}


@pytest.mark.parametrize(
    ("products", "can_set_up"),
    [(["docs", "sheets"], True), (["docs", "gmail"], False), (["gmail"], False)],
)
def test_with_onyx_s_client_a_member_sets_up_only_the_products_it_serves(
    monkeypatch: pytest.MonkeyPatch, products: list[str], can_set_up: bool
) -> None:
    entry = CATALOG["google_workspace"]
    monkeypatch.setattr(service, "onyx_client", lambda _entry: ("id", "secret"))
    urls = {product.key: product.url for product in entry.products}
    needs = [PluginNeed(name=key, url=urls[key], transport="http") for key in products]

    [view] = member_need_views(needs, [], can_set_up=False, can_add_own=True)

    assert (view.catalog_key, view.can_set_up, view.can_set_up_personally) == (
        "google_workspace",
        can_set_up,
        can_set_up,
    )


def test_a_local_server_is_not_available_and_no_one_sets_it_up() -> None:
    need = PluginNeed(name="local", url=None, transport="stdio")

    [view] = member_need_views([need], [], can_set_up=True)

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


def test_a_plugin_that_needs_only_an_off_product_uses_the_integration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    integration = _integration(
        7, IntegrationKind.MCP, "https://mail.example.com/mcp"
    ).model_copy(update={"off_server_urls": ["https://files.example.com/mcp"]})
    version = uuid4()
    need = PluginNeed(
        name="files", url="https://files.example.com/mcp", transport="http"
    )
    monkeypatch.setattr(
        plugin_needs,
        "load_user_plugin_states",
        lambda *_args, **_kwargs: [
            MagicMock(enabled=True, version_id=version, plugin_name="drive")
        ],
    )
    monkeypatch.setattr(
        plugin_needs,
        "get_versions_needs",
        lambda *_args, **_kwargs: {version: [need]},
    )

    [view] = plugin_needs.with_plugin_users(
        MagicMock(id=uuid4()), [integration], MagicMock()
    )

    assert view.used_by_plugins == ["drive"]
    # The hooks match tools: an off product has none.
    assert plugin_needs.need_server_keys([need], [integration]) == [
        ("files", frozenset())
    ]


def _no_access(
    integration: MemberIntegration, *, listed: bool, can_manage: bool
) -> MemberIntegration:
    return integration.model_copy(
        update={
            "listed": listed,
            "access": integration.access.model_copy(
                update={
                    "state": MemberIntegrationState.NOT_AVAILABLE,
                    "reason": IntegrationStateReason.NO_ACCESS,
                    "can_manage": can_manage,
                }
            ),
        }
    )


def test_a_need_on_an_integration_the_user_cannot_see_hides_the_integration() -> None:
    """A row that only matches plugin servers is not in the member list. A
    group-limited row is, so its view keeps its name."""
    integration = _integration(7, IntegrationKind.MCP, "https://mail.example.com/mcp")
    integration = integration.model_copy(
        update={"off_server_urls": ["https://files.example.com/mcp"]}
    )
    needs = [
        PluginNeed(name="mail", url="https://mail.example.com/mcp", transport="http"),
        PluginNeed(name="files", url="https://files.example.com/mcp", transport="http"),
    ]

    member = member_need_views(
        needs,
        [_no_access(integration, listed=False, can_manage=False)],
        can_set_up=True,
    )
    [manager] = member_need_views(
        needs,
        [_no_access(integration, listed=True, can_manage=True)],
        can_set_up=True,
    )
    [group_limited] = member_need_views(
        needs,
        [_no_access(integration, listed=True, can_manage=False)],
        can_set_up=True,
    )

    assert [
        (view.name, view.integration_id, view.state, view.reason, view.can_set_up)
        for view in member
    ] == [
        (
            name,
            None,
            PluginNeedState.NOT_AVAILABLE,
            IntegrationStateReason.NO_ACCESS,
            False,
        )
        for name in ("mail", "files")
    ]
    assert need_counts(member).integration_ids == []
    assert [
        (view.name, view.integration_id, view.reason)
        for view in (manager, group_limited)
    ] == [("integration-7", 7, IntegrationStateReason.PRODUCT_OFF)] * 2


def test_of_two_integrations_with_a_product_off_the_visible_one_wins() -> None:
    """An organization can set up one catalog entry more than once."""
    files = "https://files.example.com/mcp"
    need = PluginNeed(name="files", url=files, transport="http")
    visible = _integration(7, IntegrationKind.MCP, None).model_copy(
        update={"off_server_urls": [files]}
    )
    hidden = _no_access(
        _integration(8, IntegrationKind.MCP, None).model_copy(
            update={"off_server_urls": [files]}
        ),
        listed=False,
        can_manage=False,
    )

    for integrations in ([visible, hidden], [hidden, visible]):
        [view] = member_need_views([need], integrations, can_set_up=False)

        assert (view.name, view.integration_id, view.reason) == (
            "integration-7",
            7,
            IntegrationStateReason.PRODUCT_OFF,
        )


def test_a_usable_integration_with_the_product_off_wins_over_one_without_access() -> (
    None
):
    """Of two setups of one catalog entry, one has the product on and gives
    the user no access, and one has the product off and gives access."""
    files = "https://files.example.com/mcp"
    need = PluginNeed(name="files", url=files, transport="http")
    usable = _integration(7, IntegrationKind.MCP, None).model_copy(
        update={"off_server_urls": [files]}
    )
    for listed in (False, True):
        no_access = _no_access(
            _integration(8, IntegrationKind.MCP, files),
            listed=listed,
            can_manage=False,
        )
        for integrations in ([usable, no_access], [no_access, usable]):
            [view] = member_need_views([need], integrations, can_set_up=False)

            assert (view.integration_id, view.state, view.reason) == (
                7,
                PluginNeedState.CONNECTED,
                IntegrationStateReason.PRODUCT_OFF,
            )


def test_a_product_that_is_on_wins_over_one_that_is_off() -> None:
    files = "https://files.example.com/mcp"
    need = PluginNeed(name="files", url=files, transport="http")
    off = _integration(7, IntegrationKind.MCP, None).model_copy(
        update={"off_server_urls": [files]}
    )
    not_connected = _integration(8, IntegrationKind.MCP, files)
    not_connected = not_connected.model_copy(
        update={
            "access": not_connected.access.model_copy(
                update={"state": MemberIntegrationState.NOT_CONNECTED}
            )
        }
    )

    [view] = member_need_views([need], [off, not_connected], can_set_up=False)

    assert (view.integration_id, view.state, view.reason) == (
        8,
        PluginNeedState.NOT_CONNECTED,
        None,
    )


def test_on_a_tie_a_need_uses_a_visible_integration_then_a_managed_one() -> None:
    url = "https://tickets.test/mcp"
    need = PluginNeed(name="tickets", url=url, transport="http")
    hidden, visible, managed = (
        _no_access(
            _integration(integration_id, IntegrationKind.MCP, url),
            listed=listed,
            can_manage=can_manage,
        )
        for integration_id, listed, can_manage in (
            (1, False, False),
            (2, True, False),
            (3, True, True),
        )
    )

    [one] = need_views([need], [hidden, visible])
    [two] = need_views([need], [hidden, visible, managed])
    [view] = member_need_views([need], [hidden, visible], can_set_up=False)

    assert (one.integration_id, two.integration_id) == (2, 3)
    assert (view.name, view.integration_id, view.reason) == (
        "integration-2",
        2,
        IntegrationStateReason.NO_ACCESS,
    )


def test_a_no_access_row_that_the_user_manages_is_listed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A manager sees each integration that it manages, so a plugin need on
    it names it."""
    integrations = [
        Integration(
            id=integration_id,
            kind=IntegrationKind.MCP,
            name=f"integration-{integration_id}",
            installation_policy=PluginInstallationPolicy.NOT_AVAILABLE,
            auth_mode=IntegrationAuthMode.NONE,
            users_can_save_always_allow=True,
            extra_server_urls=[],
        )
        for integration_id in (1, 2, 3)
    ]
    monkeypatch.setattr(service, "list_mcp_servers_by_integration", lambda *_args: {})
    monkeypatch.setattr(service, "managed_integration_ids", lambda *_args: {2})

    rows = service._no_access_views(
        MagicMock(id=uuid4()), integrations, {3}, MagicMock()
    )

    assert [(row.id, row.listed) for row in rows] == [
        (1, False),
        (2, True),
        (3, True),
    ]
