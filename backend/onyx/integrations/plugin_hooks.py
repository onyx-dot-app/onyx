"""The plugin hooks that run before the calls of an integration's actions.

A plugin hook names an MCP server of its plugin (a need) and one tool of that
server. It runs for a user who runs the published version of the plugin, on
each integration of the turn that reaches the URL of that server. The Plugin
Hooks setting turns all plugin hooks off.
"""

from collections.abc import Collection, Iterable, Mapping
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from onyx.db.integration import get_extra_server_urls, list_mcp_servers_by_integration
from onyx.db.plugin import PublishedPluginHooks, list_published_plugin_hooks
from onyx.db.plugin_access import load_user_plugin_states
from onyx.server.settings.store import load_settings
from onyx.skills.models import PluginHook
from onyx.utils.url import mcp_server_match_key, mcp_server_url_problem


class TargetedPluginHook(BaseModel):
    """One hook with its plugin and the match key of its server URL."""

    model_config = ConfigDict(frozen=True)

    plugin_id: UUID
    plugin_name: str
    hook: PluginHook
    url_key: str


# Integration id -> action key -> the hooks in the order they run.
PluginHooksByAction = dict[int, dict[str, list[TargetedPluginHook]]]


def targeted_plugin_hooks(
    plugins: Iterable[PublishedPluginHooks],
) -> list[TargetedPluginHook]:
    """The hooks whose server has a URL that an integration can match, in the
    order they run: by plugin name, then in the order of the plugin's config."""
    targeted: list[TargetedPluginHook] = []
    for plugin in plugins:
        url_keys = {
            need.name: mcp_server_match_key(need.url)
            for need in plugin.needs
            if need.supported
            and need.url is not None
            and mcp_server_url_problem(need.url) is None
        }
        for hook in plugin.hooks:
            url_key = url_keys.get(hook.need_name)
            if url_key is not None:
                targeted.append(
                    TargetedPluginHook(
                        plugin_id=plugin.plugin_id,
                        plugin_name=plugin.plugin_name,
                        hook=hook,
                        url_key=url_key,
                    )
                )
    return targeted


def plugin_hooks_enabled() -> bool:
    """The Plugin Hooks setting. A setting that cannot be read raises, so a
    turn does not run without a hook that an admin left on."""
    return load_settings(raise_on_error=True).plugin_hooks_enabled


def published_plugin_hooks(db_session: Session) -> list[TargetedPluginHook]:
    """The hooks of each published plugin, for the checks at save time."""
    return targeted_plugin_hooks(list_published_plugin_hooks(db_session))


def user_plugin_hooks(
    user_id: UUID | None, db_session: Session
) -> list[TargetedPluginHook]:
    """The plugin hooks that run for the user: the hooks of each plugin that
    the user has on, when the user runs its published version. An author or
    an editor who runs a newer version runs no hook of that plugin, because
    no admin approved that version. A caller with no user runs none."""
    if user_id is None:
        return []
    published = list_published_plugin_hooks(db_session)
    if not published or not plugin_hooks_enabled():
        return []
    running = {
        state.plugin_id: state.version_id
        for state in load_user_plugin_states(
            [user_id],
            db_session,
            [plugin.plugin_id for plugin in published],
            runnable_only=True,
        )
    }
    return targeted_plugin_hooks(
        plugin
        for plugin in published
        if running.get(plugin.plugin_id) == plugin.version_id
    )


def integration_url_keys(
    integration_ids: Collection[int], db_session: Session
) -> dict[int, set[str]]:
    """The match keys of the server URLs of each MCP integration."""
    servers = list_mcp_servers_by_integration(list(integration_ids), db_session)
    extra = get_extra_server_urls(list(integration_ids), db_session)
    keys: dict[int, set[str]] = {}
    for integration_id in integration_ids:
        if integration_id not in servers:
            continue
        urls = [servers[integration_id].server_url, *extra.get(integration_id, [])]
        keys[integration_id] = {
            key for url in urls if (key := mcp_server_match_key(url)) is not None
        }
    return keys


def hooks_by_action(
    hooks: Iterable[TargetedPluginHook], url_keys: Mapping[int, set[str]]
) -> PluginHooksByAction:
    """The hooks of each action of each integration. The action key of an MCP
    tool is its tool name."""
    by_action: PluginHooksByAction = {}
    for hook in hooks:
        for integration_id, keys in url_keys.items():
            if hook.url_key in keys:
                by_action.setdefault(integration_id, {}).setdefault(
                    hook.hook.tool_name, []
                ).append(hook)
    return by_action


def integration_plugin_hooks(
    hooks: Iterable[TargetedPluginHook],
    integration_ids: Collection[int],
    db_session: Session,
) -> PluginHooksByAction:
    hooks = list(hooks)
    if not hooks or not integration_ids:
        return {}
    return hooks_by_action(hooks, integration_url_keys(integration_ids, db_session))
