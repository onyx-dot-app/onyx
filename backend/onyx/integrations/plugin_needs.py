"""A plugin never gives access to an integration: each match shows the user's own state of that integration."""

from collections.abc import Iterable, Sequence
from uuid import UUID

from sqlalchemy.orm import Session

from onyx.auth.permissions import has_permission
from onyx.db.enums import IntegrationKind, Permission, PermissionAuthority
from onyx.db.integration import (
    get_extra_server_urls,
    list_mcp_servers_by_integration,
)
from onyx.db.integration_access import (
    load_user_integration_states,
    set_integration_preferences__no_commit,
)
from onyx.db.models import User
from onyx.db.plugin import get_versions_needs, list_organization_plugin_versions
from onyx.db.plugin_access import load_user_plugin_states
from onyx.integrations.connection_models import ConnectionState
from onyx.integrations.integration_catalog import CATALOG
from onyx.integrations.models import (
    IntegrationStateReason,
    NeedCounts,
    PluginNeedState,
    PluginNeedView,
    RequestedPlugin,
    RequestedServer,
)
from onyx.integrations.service import list_member_integrations
from onyx.server.features.integrations.models import (
    MemberIntegration,
    MemberIntegrationState,
)
from onyx.skills.models import PluginNeed
from onyx.utils.url import mcp_server_match_key, mcp_server_url_problem

_STATE_RANK: dict[MemberIntegrationState, int] = {
    MemberIntegrationState.CONNECTED: 0,
    MemberIntegrationState.NOT_CONNECTED: 1,
    MemberIntegrationState.NOT_AVAILABLE: 2,
}


def _integrations_by_url(
    integrations: Sequence[MemberIntegration],
) -> dict[str, list[MemberIntegration]]:
    by_url: dict[str, list[MemberIntegration]] = {}
    for integration in integrations:
        urls = [*integration.extra_server_urls, *integration.mcp_server_urls]
        keys = {mcp_server_match_key(url) for url in urls}
        for key in keys:
            if key is not None:
                by_url.setdefault(key, []).append(integration)
    return by_url


def _checked_need(need: PluginNeed) -> PluginNeed:
    url_problem = mcp_server_url_problem(need.url) if need.url else None
    if url_problem is None:
        return need
    # A version saved before a URL rule existed still holds that URL.
    return need.model_copy(update={"url": None, "url_problem": url_problem})


def _url_matches(
    need: PluginNeed, by_url: dict[str, list[MemberIntegration]]
) -> list[MemberIntegration]:
    key = mcp_server_match_key(need.url) if need.url is not None else None
    return by_url.get(key, []) if key is not None else []


def need_integration_ids(
    needs: Iterable[PluginNeed], integrations: Sequence[MemberIntegration]
) -> list[tuple[str, frozenset[int]]]:
    """Each need's server name, with the integrations whose server it is:
    none for an unsupported need. Unlike ``need_views``, every integration
    that shares a need's URL matches, not only the one closest to usable."""
    by_url = _integrations_by_url(integrations)
    matches: list[tuple[str, frozenset[int]]] = []
    for need in needs:
        need = _checked_need(need)
        ids = (
            frozenset(integration.id for integration in _url_matches(need, by_url))
            if need.supported
            else frozenset[int]()
        )
        matches.append((need.name, ids))
    return matches


def need_views(
    needs: Iterable[PluginNeed], integrations: Sequence[MemberIntegration]
) -> list[PluginNeedView]:
    by_url = _integrations_by_url(integrations)

    views: list[PluginNeedView] = []
    for need in needs:
        need = _checked_need(need)
        # Several integrations can share a server URL; the need uses the one
        # that is closest to usable: on, else with a ready sign-in.
        match = min(
            _url_matches(need, by_url),
            key=lambda integration: (
                _STATE_RANK[integration.access.state],
                integration.status.state is not ConnectionState.CONNECTED,
            ),
            default=None,
        )
        if not need.supported:
            state = PluginNeedState.NOT_SUPPORTED
        elif match is None:
            state = PluginNeedState.NOT_ADDED
        else:
            state = PluginNeedState(match.access.state.value)
        views.append(
            PluginNeedView(
                **need.model_dump(exclude={"supported"}),
                state=state,
                integration_id=(
                    match.id if need.supported and match is not None else None
                ),
            )
        )
    return views


# The catalog entry that serves each product server URL.
_CATALOG_KEY_BY_SERVER: dict[str, str] = {
    key: entry.key
    for entry in CATALOG.values()
    for product in entry.products
    if (key := mcp_server_match_key(product.url)) is not None
}


def app_need_views(
    needs: Iterable[PluginNeed],
    integrations: Sequence[MemberIntegration],
    can_set_up: bool,
) -> list[PluginNeedView]:
    """The need views that a user sees, each with the user's member state and
    its reason: one for each integration, which signs in once for all of its
    servers, and one for each app of the catalog that no integration serves
    yet. The view takes the name of the integration or the app. A need on a
    product that is off in its integration joins that integration's view
    with the reason product_off. Other needs keep a view each, as Not
    available. `can_set_up`: the user can add integrations."""
    by_id = {integration.id: integration for integration in integrations}
    off_server: dict[str, int] = {
        key: integration.id
        for integration in integrations
        for url in integration.off_server_urls
        if (key := mcp_server_match_key(url)) is not None
    }
    groups: dict[tuple[str, int | str], int] = {}
    views: list[PluginNeedView] = []
    for view in need_views(needs, integrations):
        server = mcp_server_match_key(view.url) if view.url is not None else None
        added = view.state is PluginNeedState.NOT_ADDED
        product_off = added and server is not None and server in off_server
        integration_id = (
            off_server[server]
            if product_off and server is not None
            else view.integration_id
        )
        app = (
            CATALOG.get(_CATALOG_KEY_BY_SERVER.get(server, ""))
            if added and not product_off and server is not None
            else None
        )
        integration = by_id.get(integration_id) if integration_id else None
        if integration is not None:
            group: tuple[str, int | str] = ("integration", integration.id)
            update = {
                "name": integration.name,
                "integration_id": integration.id,
                "state": PluginNeedState(integration.access.state.value),
                "reason": integration.access.reason,
                "can_set_up": integration.access.can_manage,
            }
        elif app is not None:
            group = ("app", app.key)
            update = {
                "name": app.name,
                "mcp_app": app.key,
                "state": PluginNeedState.NOT_AVAILABLE,
                "reason": IntegrationStateReason.NOT_SET_UP,
                "can_set_up": can_set_up,
            }
        else:
            views.append(
                view.model_copy(
                    update={
                        "state": PluginNeedState.NOT_AVAILABLE,
                        "reason": IntegrationStateReason.NOT_SUPPORTED
                        if view.state is PluginNeedState.NOT_SUPPORTED
                        else IntegrationStateReason.NOT_SET_UP,
                        "can_set_up": can_set_up
                        and view.state is PluginNeedState.NOT_ADDED,
                    }
                )
            )
            continue
        if group in groups:
            if product_off:
                index = groups[group]
                views[index] = views[index].model_copy(
                    update={"reason": IntegrationStateReason.PRODUCT_OFF}
                )
            continue
        if product_off:
            update["reason"] = IntegrationStateReason.PRODUCT_OFF
        groups[group] = len(views)
        views.append(view.model_copy(update=update))
    return views


def can_set_up_integrations(user: User) -> bool:
    return (
        has_permission(user, Permission.MANAGE_ACTIONS) is not PermissionAuthority.NONE
    )


def integrations_for_needs(user: User, db_session: Session) -> list[MemberIntegration]:
    """The member integrations, and a no-access row for each other
    integration, with the server URL of each no-access MCP integration for
    matching only. Never return these rows to the user."""
    integrations = list_member_integrations(user, db_session, each_integration=True)
    servers = list_mcp_servers_by_integration(
        [
            integration.id
            for integration in integrations
            if integration.kind is IntegrationKind.MCP
        ],
        db_session,
    )
    # A no-access row carries no linked URLs either; load them to match. Other
    # rows that are not available load the URLs that they carry.
    linked = get_extra_server_urls(
        [
            integration.id
            for integration in integrations
            if integration.access.state is MemberIntegrationState.NOT_AVAILABLE
        ],
        db_session,
    )
    return [
        integration.model_copy(
            update={
                **(
                    {
                        "mcp_server_urls": [
                            server.server_url
                            for server in servers[integration.id]
                            if server.enabled
                        ],
                        "off_server_urls": [
                            server.server_url
                            for server in servers[integration.id]
                            if not server.enabled
                        ],
                    }
                    if integration.id in servers
                    else {}
                ),
                **(
                    {"extra_server_urls": linked[integration.id]}
                    if integration.id in linked
                    else {}
                ),
            }
        )
        for integration in integrations
    ]


def requested_servers(user: User, db_session: Session) -> list[RequestedServer]:
    plugins = list_organization_plugin_versions(user.id, db_session)
    needs = get_versions_needs([plugin.version_id for plugin in plugins], db_session)
    if not needs:
        return []
    # Any integration of the server meets a request, also one that is Off.
    integrations = integrations_for_needs(user, db_session)
    servers: dict[str, RequestedServer] = {}
    for plugin in plugins:
        for view in need_views(needs.get(plugin.version_id, []), integrations):
            if view.state is not PluginNeedState.NOT_ADDED or view.url is None:
                continue
            key = mcp_server_match_key(view.url)
            if key is None:
                continue
            # A catalog entry is one request for all of its servers.
            catalog_key = _CATALOG_KEY_BY_SERVER.get(key)
            server = servers.setdefault(
                f"catalog:{catalog_key}" if catalog_key is not None else key,
                RequestedServer(
                    name=(
                        CATALOG[catalog_key].name
                        if catalog_key is not None
                        else view.name
                    ),
                    url=view.url,
                    transport=view.transport,
                    catalog_key=catalog_key,
                    plugins=[],
                ),
            )
            if all(existing.id != plugin.plugin_id for existing in server.plugins):
                server.plugins.append(
                    RequestedPlugin(id=plugin.plugin_id, name=plugin.name)
                )
    return sorted(
        servers.values(), key=lambda server: (-len(server.plugins), server.name.lower())
    )


def need_counts(views: Sequence[PluginNeedView]) -> NeedCounts:
    supported = [view for view in views if view.supported]
    return NeedCounts(
        available_count=sum(
            view.state is PluginNeedState.CONNECTED for view in supported
        ),
        needed_count=len(supported),
        integration_ids=sorted(
            {view.integration_id for view in views if view.integration_id is not None}
        ),
    )


def needs_of_versions(
    user: User, version_ids: Iterable[UUID], db_session: Session
) -> dict[UUID, list[PluginNeedView]]:
    needs = {
        version_id: version_needs
        for version_id, version_needs in get_versions_needs(
            version_ids, db_session
        ).items()
        if version_needs
    }
    if not needs:
        return {}
    integrations = integrations_for_needs(user, db_session)
    return {
        version_id: app_need_views(
            version_needs, integrations, can_set_up_integrations(user)
        )
        for version_id, version_needs in needs.items()
    }


def turn_on_needed_integrations__no_commit(
    user: User, needs: Sequence[PluginNeed], db_session: Session
) -> bool:
    if not needs:
        return False
    integrations = integrations_for_needs(user, db_session)
    connected = {
        integration.id
        for integration in integrations
        if integration.status.state is ConnectionState.CONNECTED
    }
    to_turn_on = {
        view.integration_id
        for view in need_views(needs, integrations)
        if view.state is PluginNeedState.NOT_CONNECTED
        and view.integration_id in connected
    }
    # Access can change after the integrations load: skip the ones the user
    # lost, so that one change does not fail every enable of the request.
    still_accessible = [
        state.integration_id
        for state in load_user_integration_states([user.id], db_session, to_turn_on)
    ]
    set_integration_preferences__no_commit(user.id, still_accessible, True, db_session)
    return bool(still_accessible)


def unavailable_need_names(
    user: User, version_ids: Iterable[UUID], db_session: Session
) -> list[str]:
    return sorted(
        {
            view.name
            for views in needs_of_versions(user, version_ids, db_session).values()
            for view in views
            if view.state is not PluginNeedState.CONNECTED
        }
    )


def with_plugin_users(
    user: User, integrations: Sequence[MemberIntegration], db_session: Session
) -> list[MemberIntegration]:
    """The integrations, each with the names of the user's installed plugins
    (turned on for the user, Required ones too) that need it. The user
    disconnects such an integration only after uninstalling the plugins."""
    plugins = [
        state
        for state in load_user_plugin_states([user.id], db_session)
        if state.enabled
    ]
    needs = (
        get_versions_needs({plugin.version_id for plugin in plugins}, db_session)
        if plugins
        else {}
    )
    users: dict[int, set[str]] = {}
    for plugin in plugins:
        for _server, integration_ids in need_integration_ids(
            needs.get(plugin.version_id, []), integrations
        ):
            for integration_id in integration_ids:
                users.setdefault(integration_id, set()).add(plugin.plugin_name)
    return [
        integration.model_copy(
            update={"used_by_plugins": sorted(users.get(integration.id, set()))}
        )
        for integration in integrations
    ]
