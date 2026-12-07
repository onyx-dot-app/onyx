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
from collections.abc import Mapping, Sequence
from typing import Final
from uuid import UUID

from pydantic import BaseModel, ConfigDict, JsonValue
from sqlalchemy.orm import Session

from onyx.db.plugin import get_versions_hooks
from onyx.db.plugin_access import load_user_plugin_states
from onyx.file_store.file_store import get_default_file_store
from onyx.server.features.sandbox.harness_base import HarnessSandbox
from onyx.server.features.sandbox.models import (
    HarnessSandboxRef,
    chat_skill_folder,
    session_workspace,
)
from onyx.skills.bundle import PLUGIN_BUNDLE_LAYOUT, open_bundle_zip
from onyx.skills.models import PluginHook
from onyx.skills.plugin_hooks import DEFAULT_HOOK_TIMEOUT_SECONDS
from onyx.skills.validation import load_stored_custom_skill_bundle
from onyx.utils.logger import setup_logger
from onyx.utils.threadpool_concurrency import run_functions_tuples_in_parallel

logger = setup_logger()

# Bytes kept of each of a hook's stdout and stderr.
HOOK_OUTPUT_MAX_BYTES: Final = 64 * 1024
# Hooks of one event that run at the same time.
_HOOK_WORKERS: Final = 8
# Exit code 2 blocks the event (spec).
BLOCKING_EXIT_CODE: Final = 2


class ActivePluginHook(BaseModel):
    """A hook that runs for a user, with the plugin version it comes from."""

    model_config = ConfigDict(frozen=True)

    plugin_id: UUID
    plugin_name: str
    version_id: UUID
    bundle_file_id: str
    hook: PluginHook


class HookRun(BaseModel):
    """The end of one hook run."""

    model_config = ConfigDict(frozen=True)

    hook: ActivePluginHook
    exit_code: int | None
    stdout: str = ""
    stderr: str = ""
    # Why the hook did not finish: a timeout, a signal, or a sandbox error.
    error: str | None = None

    @property
    def blocks(self) -> bool:
        """Exit code 2, or an error of a hook with ``onFailure: "block"``."""
        if self.exit_code == BLOCKING_EXIT_CODE:
            return True
        failed = self.error is not None or self.exit_code not in (0, None)
        return failed and self.hook.hook.block_on_failure

    @property
    def block_reason(self) -> str:
        reason = self.stderr.strip() or self.error or self.stdout.strip()
        return reason or f"A hook of the {self.hook.plugin_name} plugin blocked this."

    @property
    def output(self) -> dict[str, JsonValue] | None:
        """The JSON object on stdout of a hook that exited 0, else None."""
        if self.exit_code != 0:
            return None
        try:
            value = json.loads(self.stdout)
        except ValueError:
            return None
        return value if isinstance(value, dict) else None

    @property
    def context(self) -> str | None:
        """The plain text on stdout of a hook that exited 0, else None."""
        if self.exit_code != 0 or self.output is not None:
            return None
        return self.stdout.strip() or None


def active_plugin_hooks(user_id: UUID, db_session: Session) -> list[ActivePluginHook]:
    """The hooks that Onyx runs, of the plugins that are on for the user, at
    the version the user runs. Turning a plugin on runs all its hooks, as in
    Claude Code."""
    states = [
        state
        for state in load_user_plugin_states([user_id], db_session, runnable_only=True)
        if state.enabled and state.can_run and state.bundle_file_id is not None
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
    source of a SessionStart. No matcher, or no value, matches all. A matcher
    is a regular expression, as in the spec; one that is not valid matches
    only itself."""
    if hook.matcher is None or value is None:
        return True
    try:
        return re.fullmatch(hook.matcher, value) is not None
    except re.error:
        return hook.matcher == value


def plugin_root_folder(plugin_id: UUID) -> str:
    """The sandbox folder name of a plugin's files, next to the skills."""
    return f"plugin.{plugin_id.hex}"


def plugin_root(plugin_id: UUID) -> str:
    return chat_skill_folder(plugin_root_folder(plugin_id))


def _install_plugin(
    sandbox: HarnessSandbox, ref: HarnessSandboxRef, hook: ActivePluginHook
) -> None:
    """Put the plugin version's files in the sandbox, read-only, unless the
    sandbox already has that version."""
    folder = plugin_root_folder(hook.plugin_id)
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
                "CLAUDE_PLUGIN_ROOT": plugin_root(hook.plugin_id),
                "CLAUDE_PROJECT_DIR": session_workspace(ref.session_id),
            },
            timeout_seconds=hook.hook.timeout_seconds or DEFAULT_HOOK_TIMEOUT_SECONDS,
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
    raises AgentCancelled."""
    matching = [
        hook
        for hook in hooks
        if hook.hook.event == event and hook_matches(hook.hook, match)
    ]
    if not matching:
        return []
    installed: set[UUID] = set()
    for hook in matching:
        if hook.plugin_id in installed:
            continue
        installed.add(hook.plugin_id)
        try:
            _install_plugin(sandbox, ref, hook)
        except Exception:
            # The hook's command then fails, which its onFailure handles.
            logger.warning(
                "plugin_hook_install_failed plugin=%s", hook.plugin_name, exc_info=True
            )
    stdin = json.dumps(
        {
            "session_id": str(ref.session_id),
            "cwd": session_workspace(ref.session_id),
            "hook_event_name": event,
            "permission_mode": "default",
            **payload,
        }
    ).encode()
    return run_functions_tuples_in_parallel(
        [(_run_one, (sandbox, ref, hook, stdin)) for hook in matching],
        max_workers=_HOOK_WORKERS,
    )
