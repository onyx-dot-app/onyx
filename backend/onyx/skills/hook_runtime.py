"""Run plugin hooks (Claude Code hook spec) in the chat user's sandbox.

A turn loads the hooks of the plugins that are on for its user
(``active_plugin_hooks``). For an event, ``run_plugin_hooks`` installs the
files of each plugin with a matching hook in the sandbox, read-only, and runs
the matching ``command`` hooks at the same time. Each hook gets the event as
JSON on stdin, with ``CLAUDE_PLUGIN_ROOT`` set to its plugin's folder.

Exit codes follow the spec: 0 is success (stdout is JSON output, or text to
add as context), 2 blocks the event (stderr is the reason), and any other end
is an error that blocks only when the hook sets ``onFailure: "block"``. What a
result means for each event is up to the caller.
"""

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Final, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, JsonValue
from sqlalchemy.orm import Session

from onyx.db.enums import PluginHooksPolicy, PluginInstallationPolicy
from onyx.db.models import User
from onyx.db.plugin import (
    get_published_version_ids,
    get_versions_hooks,
    get_versions_needs,
)
from onyx.db.plugin_access import load_user_plugin_states
from onyx.file_store.file_store import get_default_file_store
from onyx.integrations.plugin_needs import integrations_for_needs, need_integration_ids
from onyx.llm.cancellation import check_cancelled
from onyx.server.features.sandbox.harness_base import HarnessSandbox
from onyx.server.features.sandbox.models import (
    HarnessSandboxRef,
    chat_skill_folder,
    session_workspace,
)
from onyx.server.settings.store import load_settings
from onyx.skills.bundle import PLUGIN_BUNDLE_LAYOUT, open_bundle_zip
from onyx.skills.models import (
    COMMAND_HOOK,
    PRESET_HOOK,
    ActivePluginHook,
    HookRun,
    PluginHook,
)
from onyx.skills.plugin_hooks import (
    DEFAULT_HOOK_TIMEOUT_SECONDS,
    MIN_HOOK_TIMEOUT_SECONDS,
)
from onyx.skills.validation import load_stored_custom_skill_bundle
from onyx.utils.logger import setup_logger
from onyx.utils.threadpool_concurrency import run_functions_tuples_in_parallel

logger = setup_logger()

# Bytes kept of each of a hook's stdout and stderr.
HOOK_OUTPUT_MAX_BYTES: Final = 64 * 1024
# Hooks of one event that run at the same time.
_HOOK_WORKERS: Final = 8
# A matcher of only these characters is an exact name or a list of names
# separated by "|" or ","; any other matcher is a regular expression.
_NAME_LIST_MATCHER: Final = re.compile(r"[A-Za-z0-9_\-|, ]+")
_NAME_LIST_SEPARATOR: Final = re.compile(r"[|,]")
# The install settings of plugins that the organization installs.
_ORG_INSTALLED_POLICIES: Final = frozenset(
    {PluginInstallationPolicy.REQUIRED, PluginInstallationPolicy.DEFAULT}
)


def _hooks_policy() -> PluginHooksPolicy | None:
    """The admin Plugin hooks setting, or None when it cannot be read."""
    try:
        return load_settings(raise_on_error=True).plugin_hooks
    except Exception:
        logger.warning("plugin_hooks_setting_unreadable", exc_info=True)
        return None


def active_plugin_hooks(
    user_id: UUID, db_session: Session, *, raise_on_unreadable_setting: bool = False
) -> list[ActivePluginHook]:
    """The hooks that Onyx runs, of the plugins that are on for the user, at
    the version the user runs. Turning a plugin on runs all its hooks, as in
    Claude Code. The admin Plugin hooks setting can keep only the plugins
    that the organization installs, or turn hooks off. A setting that cannot
    be read runs no hook, rather than every one; a caller for whom no hook
    is not the safe answer asks for an error instead."""
    policy = _hooks_policy()
    if policy is None:
        if raise_on_unreadable_setting:
            raise RuntimeError("The Plugin hooks setting cannot be read.")
        return []
    if policy == PluginHooksPolicy.OFF:
        return []
    states = [
        state
        for state in load_user_plugin_states([user_id], db_session, runnable_only=True)
        if state.enabled and state.can_run and state.bundle_file_id is not None
    ]
    if policy == PluginHooksPolicy.ORG_INSTALLED:
        # Only the reviewed, published version: an author or a person the
        # plugin is shared with may run a newer version that waits for review.
        published = get_published_version_ids(
            (state.plugin_id for state in states), db_session
        )
        states = [
            state
            for state in states
            if state.installation_policy in _ORG_INSTALLED_POLICIES
            and published.get(state.plugin_id) == state.version_id
        ]
    hooks_by_version = get_versions_hooks(
        (state.version_id for state in states), db_session
    )
    return [
        ActivePluginHook(
            plugin_id=state.plugin_id,
            plugin_name=state.plugin_name,
            version_id=state.version_id,
            bundle_file_id=state.bundle_file_id,
            hook=hook,
        )
        for state in sorted(states, key=lambda state: state.plugin_name)
        if state.bundle_file_id is not None
        for hook in hooks_by_version.get(state.version_id, [])
        if hook.supported
    ]


def hook_matches(hook: PluginHook, value: str | None) -> bool:
    """Whether the hook's matcher matches ``value``: a tool name, or the
    source of a SessionStart. As in Claude Code: no matcher, ``""``, ``"*"``
    or no value matches all; a matcher of letters, digits, ``_``, ``-``,
    spaces, ``|`` and ``,`` is a list of exact names; any other matcher is a
    regular expression that can match anywhere in the value. One that is not
    a valid regular expression matches only itself."""
    matcher = hook.matcher
    if matcher is None or matcher.strip() in ("", "*") or value is None:
        return True
    if _NAME_LIST_MATCHER.fullmatch(matcher):
        names = (name.strip() for name in _NAME_LIST_SEPARATOR.split(matcher))
        return value in {name for name in names if name}
    try:
        return re.search(matcher, value) is not None
    except (re.error, OverflowError, RecursionError):
        return matcher == value


def plugin_root_folder(hook: ActivePluginHook) -> str:
    """The sandbox folder name of a plugin version's files, next to the
    skills. Each version has its own folder, so a turn that installs a new
    version does not change the files of a turn that still runs the old one."""
    return f"plugin.{hook.plugin_id.hex}.{hook.version_id.hex}"


def plugin_root(hook: ActivePluginHook) -> str:
    return chat_skill_folder(plugin_root_folder(hook))


_TOO_DEEP: Final = "too_deep"


def _json_status(text: str) -> str | None:
    """None when ``text`` parses as JSON, else why not: ``too_deep`` for
    nesting past Python's recursion limit, ``invalid`` otherwise."""
    try:
        json.loads(text)
    except RecursionError:
        return _TOO_DEEP
    except ValueError:
        return "invalid"
    return None


def _install_plugin(
    sandbox: HarnessSandbox, ref: HarnessSandboxRef, hook: ActivePluginHook
) -> None:
    """Put the plugin version's files in the sandbox, read-only, unless the
    sandbox already has that version."""
    folder = plugin_root_folder(hook)
    bundle = load_stored_custom_skill_bundle(
        hook.bundle_file_id, get_default_file_store(), PLUGIN_BUNDLE_LAYOUT
    )
    with open_bundle_zip(bundle.content) as bundle_zip:
        files = {
            f"{folder}/{info.filename}": bundle_zip.read(info)
            for info in bundle_zip.infolist()
            if not info.is_dir()
        }
    sandbox.install_skill(ref, folder, str(hook.version_id), files)


def _run_one(
    sandbox: HarnessSandbox,
    ref: HarnessSandboxRef,
    hook: ActivePluginHook,
    payload: bytes,
) -> HookRun:
    command = hook.hook.command
    if command is None:
        return HookRun(hook=hook, exit_code=None, error="The hook has no command.")
    try:
        result = sandbox.run_hook_command(
            ref,
            command,
            stdin=payload,
            env={
                "CLAUDE_PLUGIN_ROOT": plugin_root(hook),
                "CLAUDE_PROJECT_DIR": session_workspace(ref.session_id),
            },
            timeout_seconds=max(
                hook.hook.timeout_seconds or DEFAULT_HOOK_TIMEOUT_SECONDS,
                MIN_HOOK_TIMEOUT_SECONDS,
            ),
            max_output_bytes=HOOK_OUTPUT_MAX_BYTES,
        )
    except Exception as exc:
        logger.warning(
            "plugin_hook_failed plugin=%s event=%s",
            hook.plugin_name,
            hook.hook.event,
            exc_info=True,
        )
        return HookRun(
            hook=hook, exit_code=None, error=f"The hook could not run: {exc}"
        )
    error = (
        None
        if result.completion == "exited"
        else (
            "The hook ran past its timeout."
            if result.completion == "deadline_exceeded"
            else f"The hook ended with {result.completion}."
        )
    )
    status = (
        _json_status(result.stdout)
        if error is None and result.stdout.lstrip().startswith("{")
        else None
    )
    if status == _TOO_DEEP:
        error = "The hook's JSON output is nested too deeply."
    elif status is not None and result.truncated:
        # Cut JSON is neither output nor context. The flag also covers stderr,
        # so JSON that still parses was not cut.
        error = (
            f"The hook's output was longer than {HOOK_OUTPUT_MAX_BYTES // 1024} KiB."
        )
    return HookRun(
        hook=hook,
        exit_code=result.exit_code,
        stdout=result.stdout,
        stderr=result.stderr,
        error=error,
    )


def run_plugin_hooks(
    sandbox: HarnessSandbox,
    ref: HarnessSandboxRef,
    hooks: Sequence[ActivePluginHook],
    event: str,
    payload: Mapping[str, JsonValue],
    *,
    match: str | None = None,
) -> list[HookRun]:
    """Run the hooks of ``event`` whose matcher matches ``match``, at the
    same time, with ``payload`` and the spec's common fields on stdin. The
    runs are in the order of ``hooks``. A Stop of the turn kills them and
    raises AgentCancelled. The admin Plugin hooks setting is read again, so
    turning hooks off stops the hooks of a response that already has them; a
    setting that cannot be read fails each hook, as its onFailure says."""
    matching = [
        hook
        for hook in hooks
        if hook.hook.event == event
        and hook.hook.type == COMMAND_HOOK
        and hook_matches(hook.hook, match)
    ]
    if not matching:
        return []
    policy = _hooks_policy()
    if policy is None:
        return [
            HookRun(
                hook=hook,
                exit_code=None,
                error="Onyx could not read the Plugin hooks setting.",
            )
            for hook in matching
        ]
    if policy == PluginHooksPolicy.OFF:
        return []
    # Keyed by the version's folder: each version installs once.
    installed: set[str] = set()
    failed: set[str] = set()
    for hook in matching:
        folder = plugin_root_folder(hook)
        if folder in installed or folder in failed:
            continue
        try:
            _install_plugin(sandbox, ref, hook)
            installed.add(folder)
        except Exception:
            # The sandbox can still hold an older version: do not run it.
            failed.add(folder)
            logger.warning(
                "plugin_hook_install_failed plugin=%s", hook.plugin_name, exc_info=True
            )
    # A Stop during the installs ends the turn even when no hook is left to
    # run and check it.
    check_cancelled()
    # The common fields come last, so the payload cannot replace them.
    stdin = json.dumps(
        {
            **payload,
            "session_id": str(ref.session_id),
            "cwd": session_workspace(ref.session_id),
            "hook_event_name": event,
            "permission_mode": "default",
        }
    ).encode()
    runs = run_functions_tuples_in_parallel(
        [
            (_run_one, (sandbox, ref, hook, stdin))
            for hook in matching
            if plugin_root_folder(hook) in installed
        ],
        max_workers=_HOOK_WORKERS,
    )
    by_hook = iter(runs)
    return [
        next(by_hook)
        if plugin_root_folder(hook) in installed
        else HookRun(
            hook=hook,
            exit_code=None,
            error="Onyx could not put the plugin's files in the sandbox.",
        )
        for hook in matching
    ]


# Onyx's own name for an integration's server. A plugin's name of this form
# is not used: it would name the tools of another integration.
_INTEGRATION_SERVER: Final = re.compile(r"integration_\d+")


class PluginServers(BaseModel):
    """The names that the hook plugins give MCP servers, matched to the
    user's integrations. Every integration that shares a need's URL gets
    the name, since chat can use any one."""

    model_config = ConfigDict(frozen=True)

    # Plugin version ID to the server name of each of its needs, with the
    # integrations whose server it is (none for an unsupported need).
    by_version: dict[UUID, dict[str, frozenset[int]]] = {}
    # Integration ID to the names that any hook plugin gives its server.
    names: dict[int, frozenset[str]] = {}

    @classmethod
    def from_versions(
        cls, by_version: dict[UUID, dict[str, frozenset[int]]]
    ) -> "PluginServers":
        names: dict[int, set[str]] = {}
        for servers in by_version.values():
            for name, integration_ids in servers.items():
                for integration_id in integration_ids:
                    names.setdefault(integration_id, set()).add(name)
        return cls(
            by_version=by_version,
            names={key: frozenset(value) for key, value in names.items()},
        )

    def targets(self, name: str) -> set[frozenset[int]]:
        """The distinct servers that the hook plugins give ``name``."""
        return {
            integration_ids
            for servers in self.by_version.values()
            if (integration_ids := servers.get(name))
        }


def plugin_servers(
    user: User, db_session: Session, hooks: Sequence[ActivePluginHook]
) -> PluginServers:
    """The MCP server names of the plugins of ``hooks``: the ``<server>`` of
    a ``mcp__<server>__<tool>`` matcher."""
    needs = get_versions_needs({hook.version_id for hook in hooks}, db_session)
    if not any(needs.values()):
        return PluginServers()
    integrations = integrations_for_needs(user, db_session)
    by_version: dict[UUID, dict[str, frozenset[int]]] = {}
    for version_id, version_needs in needs.items():
        servers = by_version.setdefault(version_id, {})
        for name, integration_ids in need_integration_ids(version_needs, integrations):
            if _INTEGRATION_SERVER.fullmatch(name):
                continue
            servers[name] = servers.get(name, frozenset()) | integration_ids
    return PluginServers.from_versions(by_version)


def integration_tool_names(
    integration_id: int, action: str, server_names: Mapping[int, Iterable[str]]
) -> list[str]:
    """The Claude Code names of an integration's action: one
    ``mcp__<server>__<action>`` for each name a plugin gives the server, and
    always ``mcp__integration_<id>__<action>``, so a plugin that names the
    server does not take that name away."""
    servers = sorted(server_names.get(integration_id, ()))
    return [
        *(f"mcp__{server}__{action}" for server in servers),
        f"mcp__integration_{integration_id}__{action}",
    ]


class ToolPresets(BaseModel):
    """The preset hooks of one tool."""

    model_config = ConfigDict(frozen=True)

    # The presets that set the tool's arguments.
    applied: list[ActivePluginHook] = []
    # The presets that name the tool by a server name that the hook plugins
    # give to more than one server: the tool cannot run.
    ambiguous: list[ActivePluginHook] = []


def _preset_target(
    hook: ActivePluginHook, integration_id: int, action: str, servers: PluginServers
) -> Literal["applied", "ambiguous"] | None:
    matcher = hook.hook.matcher
    if matcher == f"mcp__integration_{integration_id}__{action}":
        return "applied"
    own = servers.by_version.get(hook.version_id, {})
    for name in sorted(servers.names.get(integration_id, ())):
        if matcher != f"mcp__{name}__{action}":
            continue
        if name in own:
            # The preset's own plugin names this server: only its server.
            if integration_id in own[name]:
                return "applied"
            continue
        return "applied" if len(servers.targets(name)) == 1 else "ambiguous"
    return None


def tool_presets(
    hooks: Iterable[ActivePluginHook],
    names: Sequence[str],
    integration_action: tuple[int, str] | None,
    servers: PluginServers,
) -> ToolPresets:
    """The preset hooks of ``hooks`` for a tool with Claude Code ``names``.
    A preset names an integration's action by ``integration_<id>``, or by a
    server name. A name that the preset's own plugin gives a server targets
    that server only. Another plugin's name targets its server when the hook
    plugins give the name to one server; else the preset is ambiguous."""
    applied: list[ActivePluginHook] = []
    ambiguous: list[ActivePluginHook] = []
    for hook in hooks:
        if hook.hook.type != PRESET_HOOK or not hook.hook.supported:
            continue
        target = (
            _preset_target(hook, *integration_action, servers)
            if integration_action is not None
            else ("applied" if hook.hook.matcher in names else None)
        )
        if target == "applied":
            applied.append(hook)
        elif target == "ambiguous":
            ambiguous.append(hook)
    return ToolPresets(applied=applied, ambiguous=ambiguous)


def preset_action_keys(
    user: User, integration_id: int, action_keys: Iterable[str], db_session: Session
) -> set[str]:
    """The actions of the integration that a preset hook of the user's
    plugins sets arguments for, or names ambiguously. Raises when the Plugin
    hooks setting cannot be read: no preset would let the caller allow
    arguments that a preset sets."""
    hooks = active_plugin_hooks(user.id, db_session, raise_on_unreadable_setting=True)
    presets = [
        hook for hook in hooks if hook.hook.type == PRESET_HOOK and hook.hook.supported
    ]
    if not presets:
        return set()
    # Chat resolves presets with the servers of all hook plugins, so use the
    # same here: a preset can match a server that a command plugin names.
    servers = plugin_servers(user, db_session, hooks)
    matched: set[str] = set()
    for key in action_keys:
        found = tool_presets(presets, [], (integration_id, key), servers)
        if found.applied or found.ambiguous:
            matched.add(key)
    return matched
