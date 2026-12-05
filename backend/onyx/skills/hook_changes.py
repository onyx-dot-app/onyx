"""What a plugin version changes in the plugin's hooks, for the admin who
reviews it."""

import difflib
from collections.abc import Mapping
from enum import Enum

from pydantic import BaseModel, ConfigDict

from onyx.skills.models import PluginHook, PluginNeed
from onyx.utils.url import mcp_server_match_key, mcp_server_url_problem


class PluginHookChangeKind(str, Enum):
    ADDED = "added"
    CHANGED = "changed"
    UNCHANGED = "unchanged"
    REMOVED = "removed"


class ScriptDiffLineKind(str, Enum):
    CONTEXT = "context"
    ADDED = "added"
    REMOVED = "removed"


class ScriptDiffLine(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: ScriptDiffLineKind
    content: str


class PluginHookChange(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: PluginHookChangeKind
    # The hook of the reviewed version; the published hook for REMOVED.
    hook: PluginHook
    # The published hook, for CHANGED.
    previous: PluginHook | None = None
    # The URL of the MCP server that the hook names: the hook runs on the
    # integrations that reach it. None when the server has no usable URL.
    server_url: str | None = None
    # The published URL, for a CHANGED hook whose server URL changed.
    previous_server_url: str | None = None
    # Every line of the script, from the published script to the reviewed
    # one. An ADDED script has only added lines, a REMOVED one only removed
    # lines.
    script_diff: list[ScriptDiffLine]


def _script_diff(before: str, after: str) -> list[ScriptDiffLine]:
    kinds = {
        " ": ScriptDiffLineKind.CONTEXT,
        "+": ScriptDiffLineKind.ADDED,
        "-": ScriptDiffLineKind.REMOVED,
    }
    return [
        ScriptDiffLine(kind=kinds[line[0]], content=line[2:])
        for line in difflib.ndiff(before.splitlines(), after.splitlines())
        # "?" lines mark the changed characters of the line above.
        if line[0] in kinds
    ]


def hook_server_key(need: PluginNeed | None) -> str | None:
    """The match key of the server URL that the hooks of the need run on, or
    None when they do not run: the plugin has no such server, or Onyx does
    not support it. The one rule for the hooks at chat time, the review rule
    and the review view, so a version cannot change where a hook runs, or
    whether it runs, without a review."""
    if (
        need is None
        or not need.supported
        or need.url is None
        or mcp_server_url_problem(need.url) is not None
    ):
        return None
    return mcp_server_match_key(need.url)


def _server_url(need: PluginNeed | None) -> str | None:
    return need.url if need is not None and hook_server_key(need) else None


def plugin_hook_changes(
    published: list[PluginHook],
    reviewed: list[PluginHook],
    published_needs: Mapping[str, PluginNeed],
    reviewed_needs: Mapping[str, PluginNeed],
) -> list[PluginHookChange]:
    """The hooks of the reviewed version in their order, each compared with
    the published hook of the same matcher and script path, then the
    published hooks that the reviewed version does not have. The needs are
    the MCP servers of each version, by name: a hook whose server changed
    (``hook_server_key``) is CHANGED, because it runs on other integrations."""
    remaining: dict[tuple[str, str], list[PluginHook]] = {}
    for hook in published:
        remaining.setdefault((hook.matcher, hook.script_path), []).append(hook)
    changes: list[PluginHookChange] = []
    for hook in reviewed:
        earlier = remaining.get((hook.matcher, hook.script_path))
        previous = earlier.pop(0) if earlier else None
        need = reviewed_needs.get(hook.need_name)
        server_url = _server_url(need)
        if previous is None:
            changes.append(
                PluginHookChange(
                    kind=PluginHookChangeKind.ADDED,
                    hook=hook,
                    server_url=server_url,
                    script_diff=_script_diff("", hook.script),
                )
            )
            continue
        previous_need = published_needs.get(previous.need_name)
        previous_url = _server_url(previous_need)
        moved = hook_server_key(previous_need) != hook_server_key(need)
        if previous == hook and not moved:
            changes.append(
                PluginHookChange(
                    kind=PluginHookChangeKind.UNCHANGED,
                    hook=hook,
                    server_url=server_url,
                    script_diff=_script_diff(hook.script, hook.script),
                )
            )
        else:
            changes.append(
                PluginHookChange(
                    kind=PluginHookChangeKind.CHANGED,
                    hook=hook,
                    previous=previous,
                    server_url=server_url,
                    previous_server_url=previous_url if moved else None,
                    script_diff=_script_diff(previous.script, hook.script),
                )
            )
    changes.extend(
        PluginHookChange(
            kind=PluginHookChangeKind.REMOVED,
            hook=hook,
            server_url=_server_url(published_needs.get(hook.need_name)),
            script_diff=_script_diff(hook.script, ""),
        )
        for hooks in remaining.values()
        for hook in hooks
    )
    return changes
