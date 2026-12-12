"""A plugin never gives access to an integration: each match shows the user's own state of that integration."""

from collections.abc import Iterable, Sequence
from uuid import UUID

from sqlalchemy.orm import Session

from onyx.db.enums import IntegrationKind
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
from onyx.integrations.connection_models import ConnectionState
from onyx.integrations.integration_catalog import catalog_product_of
from onyx.integrations.models import (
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
from onyx.skills.models import PluginNeed, ServerKey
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
        urls = [*integration.extra_server_urls, *integration.mcp_servers.values()]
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


def need_server_keys(
    needs: Iterable[PluginNeed], integrations: Sequence[MemberIntegration]
) -> list[tuple[str, frozenset[ServerKey]]]:
    """Each need's server name, with the servers at its URL: none for an
    unsupported need. A URL that an admin linked to an integration names each
    server of it. Unlike ``need_views``, every integration that shares a
    need's URL matches, not only the one closest to usable."""
    by_url = _integrations_by_url(integrations)
    matches: list[tuple[str, frozenset[ServerKey]]] = []
    for need in needs:
        need = _checked_need(need)
        key = mcp_server_match_key(need.url) if need.url is not None else None
        keys: set[ServerKey] = set()
        for integration in _url_matches(need, by_url) if need.supported else []:
            servers = [
                server_id
                for server_id, url in integration.mcp_servers.items()
                if mcp_server_match_key(url) == key
            ]
            keys.update((integration.id, server_id) for server_id in servers or [None])
        matches.append((need.name, frozenset(keys)))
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


def integrations_for_needs(user: User, db_session: Session) -> list[MemberIntegration]:
    """The member integrations, and a no-access row for each other
    integration, with the server URL of each no-access MCP integration for
    matching only. Never return these rows to the user."""
    integrations = list_member_integrations(user, db_session, each_integration=True)
    servers = list_mcp_servers_by_integration(
        [
            integration.id
            for integration in integrations
            if integration.kind is IntegrationKind.MCP and not integration.mcp_servers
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
                        "mcp_servers": {
                            server.id: server.server_url
                            for server in servers[integration.id]
                            if server.enabled
                        }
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
            match = catalog_product_of(view.url)
            server = servers.setdefault(
                f"catalog:{match.entry.key}" if match is not None else key,
                RequestedServer(
                    name=match.entry.name if match is not None else view.name,
                    url=view.url,
                    transport=view.transport,
                    catalog_key=match.entry.key if match is not None else None,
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
        version_id: need_views(version_needs, integrations)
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
