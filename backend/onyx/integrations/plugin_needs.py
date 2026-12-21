"""A plugin never gives access to an integration: each match shows the user's own state of that integration."""

from collections.abc import Iterable, Sequence
from uuid import UUID

from sqlalchemy.orm import Session

from onyx.auth.permissions import has_global_permission, has_permission
from onyx.db.enums import Permission, PermissionAuthority
from onyx.db.integration_access import (
    load_user_integration_states,
    set_integration_preferences__no_commit,
)
from onyx.db.models import User
from onyx.db.plugin import get_versions_needs, list_organization_plugin_versions
from onyx.db.plugin_access import load_user_plugin_states
from onyx.integrations.connection_models import ConnectionState
from onyx.integrations.integration_catalog import catalog_product_of, server_identity
from onyx.integrations.models import (
    IntegrationStateReason,
    NeedCounts,
    PluginNeedState,
    PluginNeedView,
    RequestedPlugin,
    RequestedServer,
)
from onyx.integrations.service import (
    catalog_product_works_personally,
    list_member_integrations,
)
from onyx.server.features.integrations.models import (
    MemberIntegration,
    MemberIntegrationState,
)
from onyx.skills.models import PluginNeed, ServerKey
from onyx.utils.url import mcp_server_url_problem

_STATE_RANK: dict[MemberIntegrationState, int] = {
    MemberIntegrationState.CONNECTED: 0,
    MemberIntegrationState.NOT_CONNECTED: 1,
    MemberIntegrationState.NOT_AVAILABLE: 2,
}


def _integrations_by_url(
    integrations: Sequence[MemberIntegration], *, off_products: bool = False
) -> dict[str, list[MemberIntegration]]:
    by_url: dict[str, list[MemberIntegration]] = {}
    for integration in integrations:
        urls = [
            *integration.extra_server_urls,
            *integration.mcp_servers.values(),
            *(integration.off_server_urls if off_products else ()),
        ]
        keys = {server_identity(url) for url in urls}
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
    key = server_identity(need.url) if need.url is not None else None
    return by_url.get(key, []) if key is not None else []


def _closest_to_usable(
    candidates: Sequence[MemberIntegration],
) -> MemberIntegration | None:
    """Of the integrations that serve one URL: the one that is on, else the
    one with a ready sign-in. On a tie, one that the user can see, then one
    that the user manages."""
    if not candidates:
        return None
    return min(
        candidates,
        key=lambda integration: (
            _STATE_RANK[integration.access.state],
            integration.status.state is not ConnectionState.CONNECTED,
            not integration.listed,
            not integration.access.can_manage,
        ),
    )


def need_server_keys(
    needs: Iterable[PluginNeed],
    integrations: Sequence[MemberIntegration],
    *,
    off_products: bool = False,
) -> list[tuple[str, frozenset[ServerKey]]]:
    """Each need's server name, with the servers at its URL: none for an
    unsupported need. A URL that an admin linked to an integration names each
    server of it. Unlike ``need_views``, every integration that shares a
    need's URL matches, not only the one closest to usable.
    ``off_products``: a product that is off in an integration matches too.
    Tools never match it, because an off product has no tools."""
    by_url = _integrations_by_url(integrations, off_products=off_products)
    matches: list[tuple[str, frozenset[ServerKey]]] = []
    for need in needs:
        need = _checked_need(need)
        key = server_identity(need.url) if need.url is not None else None
        keys: set[ServerKey] = set()
        for integration in _url_matches(need, by_url) if need.supported else []:
            servers = [
                server_id
                for server_id, url in integration.mcp_servers.items()
                if server_identity(url) == key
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
        match = _closest_to_usable(_url_matches(need, by_url))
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


def member_need_views(
    needs: Iterable[PluginNeed],
    integrations: Sequence[MemberIntegration],
    can_set_up: bool,
    can_add_own: bool = False,
) -> list[PluginNeedView]:
    """The need views that a user sees, each with the user's member state and
    its reason: one for each integration, which signs in once for all of its
    servers, and one for each catalog entry that no integration serves yet.
    When several integrations from one catalog entry serve a need, the need
    joins the one closest to usable. The view takes the name of the
    integration or the catalog entry. A need on a
    product that is off in its integration joins that integration's view
    with the reason product_off. An integration with the product on wins,
    unless the user can use or see only an integration with the product
    off. Other needs keep a view each, as Not
    available. A need on an integration that the user cannot see
    (``MemberIntegration.listed``) keeps the need's own name and no
    integration ID: it is Not available (no_access). `can_set_up`: the user
    can add integrations for the organization. `can_add_own`: the user can add
    their own, so a catalog entry that works personally can be set up too."""
    by_id = {integration.id: integration for integration in integrations}
    off_keys = {
        integration.id: {server_identity(url) for url in integration.off_server_urls}
        for integration in integrations
    }
    groups: dict[tuple[str, int | str], int] = {}
    views: list[PluginNeedView] = []
    for view in need_views(needs, integrations):
        server = server_identity(view.url) if view.url is not None else None
        added = view.state is PluginNeedState.NOT_ADDED
        on_match = (
            by_id.get(view.integration_id) if view.integration_id is not None else None
        )
        off_match = (
            _closest_to_usable(
                [
                    integration
                    for integration in integrations
                    if server in off_keys[integration.id]
                ]
            )
            if server is not None
            and view.state in (PluginNeedState.NOT_ADDED, PluginNeedState.NOT_AVAILABLE)
            else None
        )
        # A product that is on wins over a product that is off, unless the
        # user can use or see only the integration with the product off.
        if (
            on_match is not None
            and off_match is not None
            and (_STATE_RANK[on_match.access.state], not on_match.listed)
            <= (_STATE_RANK[off_match.access.state], not off_match.listed)
        ):
            off_match = None
        product_off = off_match is not None
        match = (
            catalog_product_of(view.url)
            if added and not product_off and view.url is not None
            else None
        )
        entry = match.entry if match is not None else None
        # A product that needs an organization client keeps the entry admin-only.
        personal = (
            match is not None
            and can_add_own
            and catalog_product_works_personally(match.entry, match.product)
        )
        integration = off_match if off_match is not None else on_match
        if integration is not None and not integration.listed:
            views.append(
                view.model_copy(
                    update={
                        "integration_id": None,
                        "state": PluginNeedState.NOT_AVAILABLE,
                        "reason": IntegrationStateReason.NO_ACCESS,
                    }
                )
            )
            continue
        if integration is not None:
            group: tuple[str, int | str] = ("integration", integration.id)
            update = {
                "name": integration.name,
                "integration_id": integration.id,
                "state": PluginNeedState(integration.access.state.value),
                "reason": integration.access.reason,
                "can_set_up": integration.access.can_manage,
            }
        elif entry is not None:
            group = ("catalog", entry.key)
            update = {
                "name": entry.name,
                "catalog_key": entry.key,
                "state": PluginNeedState.NOT_AVAILABLE,
                "reason": IntegrationStateReason.NOT_SET_UP,
                "can_set_up": can_set_up or personal,
                "can_set_up_personally": personal,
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
            if entry is not None and not (can_set_up or personal):
                index = groups[group]
                views[index] = views[index].model_copy(update={"can_set_up": False})
            if entry is not None and not personal:
                index = groups[group]
                views[index] = views[index].model_copy(
                    update={"can_set_up_personally": False}
                )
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


def can_add_own_integrations(user: User) -> bool:
    return has_global_permission(user, Permission.CREATE_INTEGRATIONS)


def requested_servers(user: User, db_session: Session) -> list[RequestedServer]:
    plugins = list_organization_plugin_versions(user.id, db_session)
    needs = get_versions_needs([plugin.version_id for plugin in plugins], db_session)
    if not needs:
        return []
    # Any integration of the server meets a request, also one that is Off.
    integrations = list_member_integrations(user, db_session, each_integration=True)
    servers: dict[str, RequestedServer] = {}
    for plugin in plugins:
        for view in need_views(needs.get(plugin.version_id, []), integrations):
            if view.state is not PluginNeedState.NOT_ADDED or view.url is None:
                continue
            key = server_identity(view.url)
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


def _need_met(view: PluginNeedView) -> bool:
    # A view of a connected integration holds the needs on its products that
    # are off too: the plugin cannot use those.
    return (
        view.state is PluginNeedState.CONNECTED
        and view.reason is not IntegrationStateReason.PRODUCT_OFF
    )


def need_counts(views: Sequence[PluginNeedView]) -> NeedCounts:
    supported = [view for view in views if view.supported]
    return NeedCounts(
        available_count=sum(_need_met(view) for view in supported),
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
    integrations = list_member_integrations(user, db_session, each_integration=True)
    return {
        version_id: member_need_views(
            version_needs,
            integrations,
            can_set_up_integrations(user),
            can_add_own_integrations(user),
        )
        for version_id, version_needs in needs.items()
    }


def turn_on_needed_integrations__no_commit(
    user: User, needs: Sequence[PluginNeed], db_session: Session
) -> bool:
    if not needs:
        return False
    integrations = list_member_integrations(user, db_session, each_integration=True)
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
            if not _need_met(view)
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
        for _server, keys in need_server_keys(
            needs.get(plugin.version_id, []), integrations, off_products=True
        ):
            for integration_id, _server_id in keys:
                users.setdefault(integration_id, set()).add(plugin.plugin_name)
    return [
        integration.model_copy(
            update={"used_by_plugins": sorted(users.get(integration.id, set()))}
        )
        for integration in integrations
    ]
