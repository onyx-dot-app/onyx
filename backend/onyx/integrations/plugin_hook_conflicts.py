"""The checks at save time that no two steps set one argument of an action.

The steps of an action run in this order: the hooks of plugins, the agent's
argument overrides, the agent's hook. A call fails closed when two steps set
one argument, so a save that makes such a conflict is refused first.
"""

from collections.abc import Collection, Iterable
from typing import Any
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.orm import Session

from onyx.db.integration_policy import list_persona_integration_links
from onyx.db.models import Plugin
from onyx.db.plugin import (
    PublishedPluginHooks,
    get_versions_hooks,
    get_versions_needs,
)
from onyx.db.tool_hooks import (
    list_agent_hooks_of_integrations,
    list_agent_link_settings_of_integrations,
    list_mcp_integration_ids,
    list_persona_tool_hooks,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.models import ActionSettings
from onyx.integrations.plugin_hooks import (
    TargetedPluginHook,
    integration_plugin_hooks,
    integration_url_keys,
    published_plugin_hooks,
    targeted_plugin_hooks,
)
from onyx.tools.tool_hooks.models import ToolHookSource, ToolHookSourceKind
from onyx.tools.tool_hooks.step import ArgumentStep, argument_conflict_message

AGENT_OVERRIDES_LABEL = "the agent's argument overrides"
AGENT_HOOK_LABEL = "the agent's hook"


def stored_argument_overrides(
    raw: dict[str, Any] | None,
) -> dict[str, dict[str, str]]:
    """The overrides of stored link settings. Settings that do not parse
    block each action of the link (integrations/policy.py), so they set no
    argument."""
    try:
        return ActionSettings.model_validate(raw or {}).argument_overrides
    except ValidationError:
        return {}


def _plugin_steps(hooks: Iterable[TargetedPluginHook]) -> list[ArgumentStep]:
    return [
        ArgumentStep(
            label=ToolHookSource(
                kind=ToolHookSourceKind.PLUGIN, plugin_name=hook.plugin_name
            ).label,
            sets_arguments=frozenset(hook.hook.sets_arguments),
        )
        for hook in hooks
    ]


def agent_action_conflict(
    db_session: Session,
    *,
    integration_id: int,
    action_key: str,
    overrides: Collection[str],
    hook_sets: Collection[str],
) -> str | None:
    """The conflict between the published plugin hooks of the action, the
    agent's overrides for it and the agent's hook for it, or None."""
    plugin_hooks = (
        integration_plugin_hooks(
            published_plugin_hooks(db_session), [integration_id], db_session
        )
        .get(integration_id, {})
        .get(action_key, [])
    )
    return argument_conflict_message(
        [
            *_plugin_steps(plugin_hooks),
            ArgumentStep(
                label=AGENT_OVERRIDES_LABEL, sets_arguments=frozenset(overrides)
            ),
            ArgumentStep(label=AGENT_HOOK_LABEL, sets_arguments=frozenset(hook_sets)),
        ]
    )


def check_agent_hook_save(
    db_session: Session,
    *,
    persona_id: int,
    integration_id: int,
    action_key: str,
    sets_arguments: Collection[str],
) -> None:
    """Refuse the save of an agent's hook that sets an argument that the
    agent's overrides or a published plugin hook set."""
    # Read the stored rows: onyx.integrations.policy imports onyx.db.persona.
    overrides = next(
        (
            stored_argument_overrides(link.action_settings)
            for link in list_persona_integration_links(db_session, persona_id)
            if link.integration_id == integration_id
        ),
        {},
    )
    message = agent_action_conflict(
        db_session,
        integration_id=integration_id,
        action_key=action_key,
        overrides=overrides.get(action_key, {}),
        hook_sets=sets_arguments,
    )
    if message is not None:
        raise OnyxError(OnyxErrorCode.CONFLICT, message)


def agent_overrides_conflict(
    db_session: Session,
    *,
    persona_id: int,
    integration_id: int,
    overrides: dict[str, dict[str, str]],
) -> str | None:
    """The first conflict of the overrides of an agent's link with the
    agent's hooks and the published plugin hooks, or None."""
    hook_sets = {
        hook.action_key: hook.sets_arguments
        for hook in list_persona_tool_hooks(db_session, persona_id)
        if hook.integration_id == integration_id
    }
    for action_key, arguments in sorted(overrides.items()):
        message = agent_action_conflict(
            db_session,
            integration_id=integration_id,
            action_key=action_key,
            overrides=arguments,
            hook_sets=hook_sets.get(action_key, []),
        )
        if message is not None:
            return message
    return None


def _agent_steps(
    db_session: Session, integration_ids: Collection[int], action_key: str
) -> list[list[ArgumentStep]]:
    """The steps of each agent for the action, one list for each agent link."""
    by_link: dict[tuple[str, int], list[ArgumentStep]] = {}
    for name, integration_id, raw in list_agent_link_settings_of_integrations(
        db_session, integration_ids
    ):
        arguments = stored_argument_overrides(raw).get(action_key)
        if arguments:
            by_link.setdefault((name, integration_id), []).append(
                ArgumentStep(
                    label=f"the argument overrides of the agent {name!r}",
                    sets_arguments=frozenset(arguments),
                )
            )
    for name, hook in list_agent_hooks_of_integrations(db_session, integration_ids):
        if hook.action_key == action_key:
            by_link.setdefault((name, hook.integration_id), []).append(
                ArgumentStep(
                    label=f"the hook of the agent {name!r}",
                    sets_arguments=frozenset(hook.sets_arguments),
                )
            )
    return list(by_link.values())


def plugin_version_conflict(
    plugin: Plugin, version_id: UUID, db_session: Session
) -> str | None:
    """The first conflict that the publish of the version makes: two hooks
    of the version, a hook of another published plugin, or the overrides or
    the hook of an agent set the same argument of one action. None when the
    version has no hooks or no conflict."""
    hooks = get_versions_hooks([version_id], db_session).get(version_id)
    if not hooks:
        return None
    needs = get_versions_needs([version_id], db_session).get(version_id, [])
    version_hooks = targeted_plugin_hooks(
        [
            PublishedPluginHooks(
                plugin_id=plugin.id,
                plugin_name=plugin.name,
                version_id=version_id,
                hooks=tuple(hooks),
                needs=tuple(needs),
            )
        ]
    )
    if not version_hooks:
        return None
    others = [
        hook
        for hook in published_plugin_hooks(db_session)
        if hook.plugin_id != plugin.id
    ]
    url_keys = integration_url_keys(list_mcp_integration_ids(db_session), db_session)
    targets = sorted({(hook.url_key, hook.hook.tool_name) for hook in version_hooks})
    for url_key, tool_name in targets:
        plugin_steps = _plugin_steps(
            sorted(
                (
                    hook
                    for hook in [*version_hooks, *others]
                    if hook.url_key == url_key and hook.hook.tool_name == tool_name
                ),
                key=lambda hook: (hook.plugin_name, str(hook.plugin_id)),
            )
        )
        integration_ids = [
            integration_id
            for integration_id, keys in url_keys.items()
            if url_key in keys
        ]
        for steps in [[], *_agent_steps(db_session, integration_ids, tool_name)]:
            message = argument_conflict_message([*plugin_steps, *steps])
            if message is not None:
                return message
    return None


def check_plugin_version_hooks(
    plugin: Plugin, version_id: UUID, db_session: Session
) -> None:
    """Refuse the publish of a version whose hooks conflict."""
    message = plugin_version_conflict(plugin, version_id, db_session)
    if message is not None:
        raise OnyxError(OnyxErrorCode.CONFLICT, message)
