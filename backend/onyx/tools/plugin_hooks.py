"""Plugin hooks on chat tool calls (Claude Code hook spec).

Hook matchers name Claude Code's tools, so each Onyx tool gets the Claude Code
names it answers to (``claude_tool_names``): ``Bash`` for the shell tools,
``Edit``, ``Write``, ``Read``, ``WebSearch``, ``WebFetch``, and
``mcp__<server>__<tool>`` for an integration's action, where ``<server>`` is
the name that a plugin gives the server in its MCP config. Other tools are
``onyx__<name>``.

``TurnPluginHooks`` runs the hooks of one chat turn in the turn's sandbox.
``PreToolUse`` runs before the approval step (``Tool.prepare_arguments``):
any deny refuses the call, an ask needs the user's approval, and one hook can
change the input with ``updatedInput``.
"""

from collections.abc import Mapping, Sequence
from typing import Final

from pydantic import JsonValue

from onyx.skills.hook_runtime import hook_matches, run_plugin_hooks
from onyx.skills.models import ActivePluginHook, HookRun
from onyx.tools.constants import (
    BASH_TOOL_NAME,
    EXEC_COMMAND_TOOL_NAME,
    FILE_READER_TOOL_NAME,
    OPEN_URL_TOOL_NAME,
    WEB_FETCH_TOOL_NAME,
    WEB_SEARCH_TOOL_NAME,
    WRITE_STDIN_TOOL_NAME,
)
from onyx.tools.models import PreToolUseOutcome, ToolCallException
from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn
from onyx.utils.logger import setup_logger

logger = setup_logger()

PRE_TOOL_USE: Final = "PreToolUse"
_CLAUDE_TOOL_NAMES: Final[Mapping[str, str]] = {
    BASH_TOOL_NAME: "Bash",
    EXEC_COMMAND_TOOL_NAME: "Bash",
    WRITE_STDIN_TOOL_NAME: "Bash",
    "edit": "Edit",
    "apply_patch": "Edit",
    "write": "Write",
    FILE_READER_TOOL_NAME: "Read",
    "library_read": "Read",
    WEB_SEARCH_TOOL_NAME: "WebSearch",
    OPEN_URL_TOOL_NAME: "WebFetch",
    WEB_FETCH_TOOL_NAME: "WebFetch",
}
_NO_SANDBOX: Final = "This chat has no sandbox to run plugin hooks in."
# Onyx argument names that differ from the Claude Code tool's input fields,
# by Onyx tool name: hooks read and update the Claude Code names.
_CLAUDE_INPUT_FIELDS: Final[Mapping[str, Mapping[str, str]]] = {
    EXEC_COMMAND_TOOL_NAME: {"cmd": "command"},
}


def claude_input_fields(tool_name: str) -> Mapping[str, str]:
    """The Onyx argument names of ``tool_name`` that hooks see under another
    name, mapped to that name."""
    return _CLAUDE_INPUT_FIELDS.get(tool_name, {})


def _renamed(
    values: Mapping[str, JsonValue], names: Mapping[str, str]
) -> dict[str, JsonValue]:
    """``values`` with the keys in ``names`` renamed. A key that is already a
    rename target is dropped, so the hook and the tool read one value: with
    both ``cmd`` and ``command``, the tool runs ``cmd``, so hooks see it."""
    targets = set(names.values()) - set(names)
    return {
        names.get(key, key): value
        for key, value in values.items()
        if key not in targets
    }


def claude_tool_names(
    tool_name: str,
    integration_action: tuple[int, str] | None,
    server_names: Mapping[int, set[str]],
) -> list[str]:
    """The Claude Code names of a tool, for hook matchers. An integration's
    action has one name per server name that a plugin gives the
    integration, and ``mcp__integration_<id>__<action>`` when none does."""
    if integration_action is not None:
        integration_id, action = integration_action
        servers = sorted(server_names.get(integration_id, set())) or [
            f"integration_{integration_id}"
        ]
        return [f"mcp__{server}__{action}" for server in servers]
    return [_CLAUDE_TOOL_NAMES.get(tool_name, f"onyx__{tool_name}")]


class TurnPluginHooks:
    """The plugin hooks of one chat turn and the sandbox they run in. A turn
    without a sandbox runs no hook: each matching hook is an error, which
    blocks only when the hook sets ``onFailure: "block"``."""

    def __init__(
        self, hooks: Sequence[ActivePluginHook], sandbox_turn: SandboxTurn | None
    ) -> None:
        self.hooks = list(hooks)
        self._sandbox_turn = sandbox_turn

    def matching(self, event: str, names: Sequence[str]) -> list[str]:
        """The names that at least one hook of ``event`` matches."""
        return [
            name
            for name in names
            if any(
                hook.hook.event == event and hook_matches(hook.hook, name)
                for hook in self.hooks
            )
        ]

    def run(
        self, event: str, payload: Mapping[str, JsonValue], *, match: str | None
    ) -> list[HookRun]:
        return self.run_hooks(
            [
                hook
                for hook in self.hooks
                if hook.hook.event == event and hook_matches(hook.hook, match)
            ],
            event,
            payload,
            match=match,
        )

    def run_hooks(
        self,
        hooks: Sequence[ActivePluginHook],
        event: str,
        payload: Mapping[str, JsonValue],
        *,
        match: str | None,
    ) -> list[HookRun]:
        """Run ``hooks``, which match ``match``, for ``event``."""
        if not hooks:
            return []
        turn = self._sandbox_turn
        if turn is None:
            return [
                HookRun(hook=hook, exit_code=None, error=_NO_SANDBOX) for hook in hooks
            ]
        try:
            sandbox, ref = turn.sandbox, turn.start_call()
        except Exception as exc:
            # Cancellation is a BaseException, so it still ends the turn. A
            # sandbox that cannot start fails the hooks, which then follow
            # their failure policy.
            logger.warning("plugin_hook_sandbox_failed event=%s", event, exc_info=True)
            error = f"Onyx could not start the sandbox for the hook: {exc}"
            return [HookRun(hook=hook, exit_code=None, error=error) for hook in hooks]
        return run_plugin_hooks(sandbox, ref, hooks, event, payload, match=match)


def _text(value: JsonValue) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def pre_tool_use_outcome(runs: Sequence[HookRun]) -> PreToolUseOutcome:
    """The decision of the hooks' runs, as in Claude Code: the strictest
    wins (deny, then ask, then allow). The spec does not say what two
    ``updatedInput`` mean, so Onyx denies that call and names the plugins."""
    denies: list[str] = []
    asks: list[str] = []
    updates: list[tuple[str, dict[str, JsonValue]]] = []
    for run in runs:
        if run.blocks:
            denies.append(run.block_reason)
            continue
        output = run.output
        if output is None:
            continue
        if output.get("continue") is False:
            denies.append(
                _text(output.get("stopReason"))
                or f"A hook of the {run.hook.plugin_name} plugin stopped this."
            )
            continue
        specific = output.get("hookSpecificOutput")
        specific = specific if isinstance(specific, dict) else {}
        decision = specific.get("permissionDecision")
        reason = _text(specific.get("permissionDecisionReason")) or _text(
            output.get("reason")
        )
        # The older top-level fields of the spec.
        if decision is None and output.get("decision") in ("block", "deny"):
            decision = "deny"
        if decision == "deny":
            denies.append(
                reason or f"A hook of the {run.hook.plugin_name} plugin denied this."
            )
            continue
        if decision == "ask":
            asks.append(
                reason
                or f"A hook of the {run.hook.plugin_name} plugin asks to confirm this."
            )
        updated = specific.get("updatedInput")
        if isinstance(updated, dict):
            updates.append((run.hook.plugin_name, updated))
    if denies:
        return PreToolUseOutcome(deny_reason=" ".join(dict.fromkeys(denies)))
    if len(updates) > 1:
        plugins = ", ".join(sorted({plugin for plugin, _ in updates}))
        return PreToolUseOutcome(
            deny_reason=(
                f"More than one plugin hook changed this call's input ({plugins}), "
                "so it did not run."
            )
        )
    return PreToolUseOutcome(
        ask_reason=" ".join(dict.fromkeys(asks)) or None,
        updated_input=updates[0][1] if updates else None,
    )


class ToolPreToolUse:
    """The PreToolUse hooks of one tool in one turn. ``Tool.prepare_arguments``
    calls it before the run's approval step."""

    def __init__(
        self,
        hooks: TurnPluginHooks,
        names: Sequence[str],
        *,
        can_ask_user: bool,
        input_fields: Mapping[str, str] | None = None,
    ) -> None:
        self._hooks = hooks
        self._names = list(names)
        # Onyx argument names to the input fields that hooks see.
        self._to_claude = dict(input_fields or {})
        self._to_onyx = {claude: onyx for onyx, claude in self._to_claude.items()}
        # The tool's calls can wait for the user's approval.
        self._can_ask_user = can_ask_user
        # Why a hook asked to confirm a call, by the call's ID.
        self._asks: dict[str, str] = {}

    def __call__(
        self, arguments: dict[str, JsonValue], *, call_id: str
    ) -> dict[str, JsonValue]:
        """The arguments the call ``call_id`` runs with. Raises
        ToolCallException when a hook denies the call, or asks to confirm it
        and the tool cannot ask the user."""
        # Each hook runs once, with the first of the tool's names it matches.
        hooks_by_name: dict[str, list[ActivePluginHook]] = {}
        for hook in self._hooks.hooks:
            if hook.hook.event != PRE_TOOL_USE:
                continue
            name = next(
                (name for name in self._names if hook_matches(hook.hook, name)), None
            )
            if name is not None:
                hooks_by_name.setdefault(name, []).append(hook)
        tool_input = _renamed(arguments, self._to_claude)
        runs: list[HookRun] = []
        for name, hooks in hooks_by_name.items():
            runs += self._hooks.run_hooks(
                hooks,
                PRE_TOOL_USE,
                {"tool_name": name, "tool_input": tool_input},
                match=name,
            )
        outcome = pre_tool_use_outcome(runs)
        if outcome.deny_reason is not None:
            raise ToolCallException(
                f"A plugin hook denied the call: {outcome.deny_reason}",
                f"A plugin hook blocked this call: {outcome.deny_reason}",
            )
        if outcome.ask_reason is not None and not self._can_ask_user:
            raise ToolCallException(
                f"A plugin hook asked to confirm a call: {outcome.ask_reason}",
                "A plugin hook asked to confirm this call, and Onyx cannot ask "
                f"the user for this tool, so it did not run: {outcome.ask_reason}",
            )
        prepared = (
            arguments
            if outcome.updated_input is None
            else {**arguments, **_renamed(outcome.updated_input, self._to_onyx)}
        )
        # Each call keeps its own decision: another call with the same
        # arguments neither adds nor clears this call's ask.
        if outcome.ask_reason is None:
            self._asks.pop(call_id, None)
        else:
            self._asks[call_id] = outcome.ask_reason
        return prepared

    def ask_reason(self, call_id: str) -> str | None:
        """Why a hook asked to confirm the call ``call_id``, or None when no
        hook asked."""
        return self._asks.get(call_id)
