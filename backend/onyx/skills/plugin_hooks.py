"""Read a plugin's hook config, in the format of the Claude Code hook spec.

The config is ``hooks/hooks.json`` and the ``hooks`` field of plugin.json: an
inline config, a path to a JSON file, or a list of either. A config maps each
event to matcher groups, and each group lists hook entries:

    {"hooks": {"PreToolUse": [{"matcher": "Bash",
                               "hooks": [{"type": "command", "command": "..."}]}]}}

Every entry is kept. An entry that Onyx does not run (another event or type)
carries the reason, so people can see what Onyx skips.
"""

import re
from collections.abc import Callable
from typing import Final

from pydantic import JsonValue

from onyx.skills.models import (
    PRESET_HOOK,
    SUPPORTED_HOOK_EVENTS,
    SUPPORTED_HOOK_TYPES,
    PluginHook,
    strip_bidi_controls,
)
from onyx.tools.argument_overrides import check_override_template

HOOKS_JSON_PATH: Final = "hooks/hooks.json"
MAX_PLUGIN_HOOKS: Final = 100
MAX_HOOK_COMMAND_CHARS: Final = 4_000
# The spec's default and the longest timeout Onyx allows, in seconds.
DEFAULT_HOOK_TIMEOUT_SECONDS: Final = 60.0
MAX_HOOK_TIMEOUT_SECONDS: Final = 600.0
# The shortest timeout: the sandbox reads a shorter one as no timeout.
MIN_HOOK_TIMEOUT_SECONDS: Final = 0.001

# Reads a JSON file of the bundle by path; raises ValueError when it cannot.
ReadJson = Callable[[str], JsonValue]


def _event_groups(config: JsonValue) -> dict[str, JsonValue] | None:
    """The event map of one config: the ``hooks`` field of a hooks.json, or
    an inline map of events."""
    if not isinstance(config, dict):
        return None
    nested = config.get("hooks")
    if isinstance(nested, dict):
        return dict(nested)
    return {key: value for key, value in config.items() if key != "description"}


def _matcher(group: dict[str, JsonValue]) -> str | None:
    matcher = group.get("matcher")
    if not isinstance(matcher, str):
        return None
    matcher = strip_bidi_controls(matcher).strip()
    return None if matcher in {"", "*"} else matcher


def _timeout(value: JsonValue) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    # Compare before converting: a huge JSON integer overflows float().
    if value >= MAX_HOOK_TIMEOUT_SECONDS:
        return float(MAX_HOOK_TIMEOUT_SECONDS)
    # NaN compares false to everything, so it also fails `> 0`.
    if not value > 0:
        return None
    return max(float(value), MIN_HOOK_TIMEOUT_SECONDS)


# A preset hook names one tool exactly: it sets that tool's arguments. A
# plugin can give its MCP server any name, and GraphQL actions have a dot in
# their names (``query.account``), so only the characters of a name list or a
# pattern make a matcher something other than one exact name.
_NOT_AN_EXACT_TOOL_NAME: Final = re.compile(r"[|,*?+^$()\[\]{}\\]")


def _preset_arguments(value: JsonValue) -> dict[str, str] | str:
    """A preset hook's arguments, or why Onyx skips the hook."""
    if not isinstance(value, dict) or not value:
        return "A preset hook needs 'arguments': argument names to text values."
    arguments: dict[str, str] = {}
    for name, template in value.items():
        if not isinstance(template, str):
            return f"The value of the preset argument '{name}' must be text."
        try:
            arguments[name] = check_override_template(template)
        except ValueError as exc:
            return str(exc)
    return arguments


def _unsupported_reason(
    event: str, hook_type: str, command: str | None, matcher: str | None
) -> str | None:
    if event not in SUPPORTED_HOOK_EVENTS:
        return f"Onyx does not run {event} hooks yet."
    if hook_type not in SUPPORTED_HOOK_TYPES:
        return (
            f"Onyx does not run '{hook_type}' hooks. It runs 'command' and "
            "'preset' hooks."
        )
    if hook_type == PRESET_HOOK:
        if event != "PreToolUse":
            return "A preset hook runs on PreToolUse only."
        if matcher is None or _NOT_AN_EXACT_TOOL_NAME.search(matcher):
            return "A preset hook needs the exact name of one tool as its matcher."
        return None
    if command is None:
        return "A command hook needs a 'command'."
    if len(command) > MAX_HOOK_COMMAND_CHARS:
        return f"The command is longer than {MAX_HOOK_COMMAND_CHARS} characters."
    return None


def _config_hooks(config: JsonValue, source: str) -> tuple[list[PluginHook], list[str]]:
    groups_by_event = _event_groups(config)
    if groups_by_event is None:
        return [], [f"Onyx skips the hooks in {source}. They must be a JSON object."]
    hooks: list[PluginHook] = []
    warnings: list[str] = []
    for event, groups in groups_by_event.items():
        if not isinstance(groups, list):
            warnings.append(
                f"Onyx skips the {event} hooks in {source}. They must be a list."
            )
            continue
        for group in groups:
            entries = group.get("hooks") if isinstance(group, dict) else None
            if not isinstance(group, dict) or not isinstance(entries, list):
                warnings.append(
                    f"Onyx skips a {event} group in {source}. A group needs a "
                    "'hooks' list."
                )
                continue
            for entry in entries:
                hook_type = entry.get("type") if isinstance(entry, dict) else None
                if not isinstance(entry, dict) or not isinstance(hook_type, str):
                    warnings.append(
                        f"Onyx skips a {event} hook in {source}. A hook needs a 'type'."
                    )
                    continue
                arguments = (
                    _preset_arguments(entry.get("arguments"))
                    if hook_type == PRESET_HOOK
                    else None
                )
                raw_command = entry.get("command")
                command = (
                    strip_bidi_controls(raw_command).strip() or None
                    if isinstance(raw_command, str)
                    else None
                )
                matcher = _matcher(group)
                hooks.append(
                    PluginHook(
                        event=event,
                        matcher=matcher,
                        type=hook_type,
                        command=command,
                        arguments=arguments if isinstance(arguments, dict) else None,
                        timeout_seconds=_timeout(entry.get("timeout")),
                        block_on_failure=entry.get("onFailure") == "block",
                        unsupported_reason=(
                            arguments
                            if isinstance(arguments, str)
                            else _unsupported_reason(event, hook_type, command, matcher)
                        ),
                    )
                )
    return hooks, warnings


def read_plugin_hooks(
    manifest: dict[str, JsonValue],
    paths: set[str],
    read_json: ReadJson,
    manifest_path: str,
) -> tuple[list[PluginHook], list[str]]:
    """The hook entries of a plugin, from ``hooks/hooks.json`` and the
    manifest's ``hooks`` field, and a warning for each part Onyx skips. At
    most ``MAX_PLUGIN_HOOKS`` entries are kept."""
    sources: list[tuple[JsonValue, str]] = []
    declared = manifest.get("hooks")
    declared_entries = declared if isinstance(declared, list) else [declared]
    named_paths: set[str] = set()
    warnings: list[str] = []
    if "hooks" in manifest:
        for entry in declared_entries:
            if isinstance(entry, str):
                path = entry.strip().removeprefix("./")
                if path in named_paths:
                    continue
                if path not in paths:
                    warnings.append(
                        f"{manifest_path} names the hook file {entry}, which is missing."
                    )
                    continue
                named_paths.add(path)
                try:
                    sources.append((read_json(path), path))
                except ValueError as exc:
                    warnings.append(f"Onyx skips the hook file {path}. {exc}")
            else:
                sources.append((entry, manifest_path))
    if HOOKS_JSON_PATH in paths and HOOKS_JSON_PATH not in named_paths:
        try:
            sources.append((read_json(HOOKS_JSON_PATH), HOOKS_JSON_PATH))
        except ValueError as exc:
            warnings.append(f"Onyx skips {HOOKS_JSON_PATH}. {exc}")

    hooks: list[PluginHook] = []
    for config, source in sources:
        config_hooks, config_warnings = _config_hooks(config, source)
        hooks.extend(config_hooks)
        warnings.extend(config_warnings)
    if len(hooks) > MAX_PLUGIN_HOOKS:
        warnings.append(
            f"The plugin has {len(hooks)} hooks. Onyx keeps the first "
            f"{MAX_PLUGIN_HOOKS}."
        )
        hooks = hooks[:MAX_PLUGIN_HOOKS]
    return hooks, warnings
