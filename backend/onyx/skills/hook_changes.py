"""What a plugin version changes in the plugin's hooks, for the admin who
reviews it."""

import difflib
from enum import Enum

from pydantic import BaseModel, ConfigDict

from onyx.skills.models import PluginHook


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


def plugin_hook_changes(
    published: list[PluginHook], reviewed: list[PluginHook]
) -> list[PluginHookChange]:
    """The hooks of the reviewed version in their order, each compared with
    the published hook of the same matcher and script path, then the
    published hooks that the reviewed version does not have."""
    remaining: dict[tuple[str, str], list[PluginHook]] = {}
    for hook in published:
        remaining.setdefault((hook.matcher, hook.script_path), []).append(hook)
    changes: list[PluginHookChange] = []
    for hook in reviewed:
        earlier = remaining.get((hook.matcher, hook.script_path))
        previous = earlier.pop(0) if earlier else None
        if previous is None:
            changes.append(
                PluginHookChange(
                    kind=PluginHookChangeKind.ADDED,
                    hook=hook,
                    script_diff=_script_diff("", hook.script),
                )
            )
        elif previous == hook:
            changes.append(
                PluginHookChange(
                    kind=PluginHookChangeKind.UNCHANGED,
                    hook=hook,
                    script_diff=_script_diff(hook.script, hook.script),
                )
            )
        else:
            changes.append(
                PluginHookChange(
                    kind=PluginHookChangeKind.CHANGED,
                    hook=hook,
                    previous=previous,
                    script_diff=_script_diff(previous.script, hook.script),
                )
            )
    changes.extend(
        PluginHookChange(
            kind=PluginHookChangeKind.REMOVED,
            hook=hook,
            script_diff=_script_diff(hook.script, ""),
        )
        for hooks in remaining.values()
        for hook in hooks
    )
    return changes
