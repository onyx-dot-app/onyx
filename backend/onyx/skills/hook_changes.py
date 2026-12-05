"""What a plugin version changes in the plugin's hooks, for the admin who
reviews it."""

import difflib
from collections.abc import Mapping
from enum import Enum

from pydantic import BaseModel, ConfigDict

from onyx.skills.models import PluginHook
from onyx.utils.url import mcp_server_match_key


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


def same_server(first: str | None, second: str | None) -> bool:
    """Whether two server URLs of a plugin match the same integrations."""
    first_key = mcp_server_match_key(first) if first is not None else None
    second_key = mcp_server_match_key(second) if second is not None else None
    return first_key == second_key


def plugin_hook_changes(
    published: list[PluginHook],
    reviewed: list[PluginHook],
    published_urls: Mapping[str, str | None],
    reviewed_urls: Mapping[str, str | None],
) -> list[PluginHookChange]:
    """The hooks of the reviewed version in their order, each compared with
    the published hook of the same matcher and script path, then the
    published hooks that the reviewed version does not have. The URLs are
    the server URL of each need of the version, by need name: a hook whose
    server URL changed is CHANGED, because it runs on other integrations."""
    remaining: dict[tuple[str, str], list[PluginHook]] = {}
    for hook in published:
        remaining.setdefault((hook.matcher, hook.script_path), []).append(hook)
    changes: list[PluginHookChange] = []
    for hook in reviewed:
        earlier = remaining.get((hook.matcher, hook.script_path))
        previous = earlier.pop(0) if earlier else None
        server_url = reviewed_urls.get(hook.need_name)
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
        previous_url = published_urls.get(previous.need_name)
        moved = not same_server(previous_url, server_url)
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
            server_url=published_urls.get(hook.need_name),
            script_diff=_script_diff(hook.script, ""),
        )
        for hooks in remaining.values()
        for hook in hooks
    )
    return changes
