"""Plugin hooks on chat tool calls (Claude Code hook spec).

Hook matchers name Claude Code's tools, so each Onyx tool gets the Claude Code
names it answers to (``claude_tool_names``): ``Bash`` for the shell tools,
``Edit``, ``Write``, ``Read``, ``WebSearch``, ``WebFetch``, and
``mcp__<server>__<tool>`` for an integration's action, where ``<server>`` is
the name that a plugin gives the server in its MCP config or
``integration_<id>``. Other tools are ``onyx__<name>``.

``TurnPluginHooks`` runs the hooks of one chat turn in the turn's sandbox.
``PreToolUse`` runs before the approval step (``Tool.prepare_arguments``):
any deny refuses the call, an ask needs the user's approval, and one hook can
change the input with ``updatedInput``.
"""

from collections.abc import Callable, Mapping, Sequence
from typing import Final

from pydantic import JsonValue

from onyx.llm.models import ToolResult
from onyx.skills.hook_runtime import (
    hook_matches,
    integration_tool_names,
    run_plugin_hooks,
)
from onyx.skills.models import (
    COMMAND_HOOK,
    ActivePluginHook,
    HookRun,
    PluginServers,
    ToolPresets,
)
from onyx.tools.argument_overrides import render_override_templates
from onyx.tools.constants import (
    BASH_TOOL_NAME,
    EXEC_COMMAND_TOOL_NAME,
    FILE_READER_TOOL_NAME,
    OPEN_URL_TOOL_NAME,
    WEB_FETCH_TOOL_NAME,
    WEB_SEARCH_TOOL_NAME,
    WRITE_STDIN_TOOL_NAME,
)
from onyx.tools.models import (
    PreToolUseOutcome,
    PromptHookOutcome,
    ResolvedArgumentOverrides,
    ToolCallException,
)
from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn
from onyx.utils.logger import setup_logger
from onyx.utils.postgres_sanitization import sanitize_json_like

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
    # The text written to a running command is what Bash hooks inspect.
    WRITE_STDIN_TOOL_NAME: {"chars": "command"},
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
    integration_action: tuple[int, int | None, str] | None,
    servers: PluginServers,
) -> list[str]:
    """The Claude Code names of a tool, for hook matchers. An integration's
    action (integration, MCP server, action) has one name per server name
    that a plugin gives its server, and always
    ``mcp__integration_<id>__<action>``."""
    if integration_action is not None:
        return integration_tool_names(*integration_action, servers)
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
                hook.hook.event == event
                and hook.hook.type == COMMAND_HOOK
                and hook_matches(hook.hook, name)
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

    def run_for_names(
        self,
        event: str,
        names: Sequence[str],
        payload: Callable[[str], Mapping[str, JsonValue]],
    ) -> list[HookRun]:
        """Run each hook of ``event`` once, with the first of ``names`` that
        it matches: a tool can have several Claude Code names."""
        hooks_by_name: dict[str, list[ActivePluginHook]] = {}
        for hook in self.hooks:
            if hook.hook.event != event:
                continue
            name = next((name for name in names if hook_matches(hook.hook, name)), None)
            if name is not None:
                hooks_by_name.setdefault(name, []).append(hook)
        runs: list[HookRun] = []
        for name, hooks in hooks_by_name.items():
            runs += self.run_hooks(hooks, event, payload(name), match=name)
        return runs

    def run_hooks(
        self,
        hooks: Sequence[ActivePluginHook],
        event: str,
        payload: Mapping[str, JsonValue],
        *,
        match: str | None,
    ) -> list[HookRun]:
        """Run the command hooks of ``hooks``, which match ``match``, for
        ``event``. Preset hooks run on the server (Tool.argument_overrides)."""
        hooks = [hook for hook in hooks if hook.hook.type == COMMAND_HOOK]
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
        # The older top-level fields of the spec. A block denies, also when
        # the hook's specific output allows.
        if output.get("decision") in ("block", "deny"):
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
        # Why a hook asked to confirm a call, by the ID of the run that made
        # the call and the call's ID. Runs of one turn can share the tool, and
        # a provider's call IDs are unique only in one request.
        self._asks: dict[tuple[str, str], str] = {}

    def __call__(
        self, arguments: dict[str, JsonValue], *, run_id: str | None, call_id: str
    ) -> dict[str, JsonValue]:
        """The arguments the call ``call_id`` of the run ``run_id`` runs with.
        Raises ToolCallException when a hook denies the call, or asks to
        confirm it and the tool cannot ask the user. With no run, no approval
        follows, so the step keeps no ask."""
        tool_input = _renamed(arguments, self._to_claude)
        outcome = pre_tool_use_outcome(
            self._hooks.run_for_names(
                PRE_TOOL_USE,
                self._names,
                lambda name: {"tool_name": name, "tool_input": tool_input},
            )
        )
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
        updated = outcome.updated_input
        # The saved call must run as it ran live, so the changed input must
        # survive the database unchanged.
        if updated is not None and sanitize_json_like(updated) != updated:
            raise ToolCallException(
                "A plugin hook changed the input to text that cannot be saved",
                "A plugin hook changed this call's input to text with NUL or "
                "unpaired surrogate characters, so it did not run.",
            )
        prepared = (
            arguments
            if updated is None
            else {**arguments, **_renamed(updated, self._to_onyx)}
        )
        # Each call keeps its own decision: another call, of this run or of
        # another run with the same call ID, neither adds nor clears this
        # call's ask.
        if run_id is None:
            return prepared
        if outcome.ask_reason is None:
            self._asks.pop((run_id, call_id), None)
        else:
            self._asks[(run_id, call_id)] = outcome.ask_reason
        return prepared

    def ask_reason(self, run_id: str, call_id: str) -> str | None:
        """Why a hook asked to confirm the call ``call_id`` of the run
        ``run_id``, or None when no hook asked."""
        return self._asks.get((run_id, call_id))


POST_TOOL_USE: Final = "PostToolUse"
TOOL_EVENTS: Final = frozenset({PRE_TOOL_USE, POST_TOOL_USE})


def _additional_context(output: Mapping[str, JsonValue] | None) -> str | None:
    if output is None:
        return None
    specific = output.get("hookSpecificOutput")
    if not isinstance(specific, dict):
        return None
    return _text(specific.get("additionalContext"))


def post_tool_use_feedback(runs: Sequence[HookRun]) -> list[str]:
    """What the PostToolUse hooks tell the model about a call, as in Claude
    Code: the reason of a block (exit code 2, or ``decision: "block"``) and
    ``additionalContext``. Plain stdout is not shown to the model."""
    notes: list[str] = []
    for run in runs:
        if run.blocks:
            notes.append(run.block_reason)
            continue
        output = run.output
        if output is not None and output.get("decision") == "block":
            notes.append(
                _text(output.get("reason"))
                or f"A hook of the {run.hook.plugin_name} plugin flagged this result."
            )
        if (context := _additional_context(output)) is not None:
            notes.append(context)
    return list(dict.fromkeys(notes))


class ToolPostToolUse:
    """The PostToolUse hooks of one tool in one turn. ``Tool.run`` calls it
    with the result of each call that succeeded."""

    def __init__(
        self,
        hooks: TurnPluginHooks,
        names: Sequence[str],
        *,
        input_fields: Mapping[str, str] | None = None,
    ) -> None:
        self._hooks = hooks
        self._names = list(names)
        # Onyx argument names to the input fields that hooks see.
        self._to_claude = dict(input_fields or {})

    def __call__(
        self, arguments: dict[str, JsonValue], result: ToolResult
    ) -> ToolResult:
        tool_input = _renamed(arguments, self._to_claude)
        notes = post_tool_use_feedback(
            self._hooks.run_for_names(
                POST_TOOL_USE,
                self._names,
                lambda name: {
                    "tool_name": name,
                    "tool_input": tool_input,
                    "tool_response": result.content,
                },
            )
        )
        if not notes:
            return result
        feedback = "\n".join(f"Plugin hook: {note}" for note in notes)
        return result.model_copy(
            update={
                "content": f"{result.content}\n\n{feedback}",
                # The estimate was of the old content.
                "estimated_tokens": None,
            }
        )


SESSION_START: Final = "SessionStart"
USER_PROMPT_SUBMIT: Final = "UserPromptSubmit"
STOP: Final = "Stop"
TURN_EVENTS: Final = frozenset({SESSION_START, USER_PROMPT_SUBMIT, STOP})


def prompt_hook_outcome(runs: Sequence[HookRun]) -> PromptHookOutcome:
    """As in Claude Code: exit code 2, ``decision: "block"`` or
    ``continue: false`` blocks; ``additionalContext`` and plain stdout of a
    hook that exited 0 are context for the model."""
    blocks: list[str] = []
    context: list[str] = []
    for run in runs:
        if run.blocks:
            blocks.append(run.block_reason)
            continue
        output = run.output
        if output is not None and output.get("continue") is False:
            blocks.append(
                _text(output.get("stopReason"))
                or f"A hook of the {run.hook.plugin_name} plugin stopped this."
            )
            continue
        if output is not None and output.get("decision") == "block":
            blocks.append(
                _text(output.get("reason"))
                or f"A hook of the {run.hook.plugin_name} plugin blocked this."
            )
            continue
        if (added := _additional_context(output)) is not None:
            context.append(added)
        if run.context is not None:
            context.append(run.context)
    return PromptHookOutcome(
        block_reason=" ".join(dict.fromkeys(blocks)) or None,
        context=list(dict.fromkeys(context)),
    )


def stop_hook_reason(runs: Sequence[HookRun]) -> str | None:
    """The reason the Stop hooks give the model to keep going, or None to
    let the turn end: exit code 2 (stderr) or ``decision: "block"`` with a
    reason, as in Claude Code."""
    reasons: list[str] = []
    for run in runs:
        if run.blocks:
            reasons.append(run.block_reason)
            continue
        output = run.output
        if output is not None and output.get("decision") == "block":
            reasons.append(
                _text(output.get("reason"))
                or f"A hook of the {run.hook.plugin_name} plugin asks you to continue."
            )
    return " ".join(dict.fromkeys(reasons)) or None


def preset_argument_overrides(
    presets: ToolPresets,
    headers: Mapping[str, str],
    agent: ResolvedArgumentOverrides | None,
) -> ResolvedArgumentOverrides | None:
    """The argument values that the agent's overrides and the ``preset``
    hooks of the user's plugins set for one tool (``tool_presets``),
    rendered with the turn's ``headers``. Two sources that set one argument
    make it a conflict, and an ambiguous preset makes its arguments
    unresolved, so a call fails rather than pick a value."""
    applied = [
        (f"the {hook.plugin_name} plugin", hook.hook.arguments)
        for hook in presets.applied
        if hook.hook.arguments
    ]
    ambiguous: dict[str, list[str]] = {}
    for hook in presets.ambiguous:
        for argument in hook.hook.arguments or {}:
            ambiguous.setdefault(argument, []).append(f"the {hook.plugin_name} plugin")
    if not applied and not ambiguous:
        return agent
    owners: dict[str, list[str]] = {
        argument: ["the agent"]
        for argument in (agent.argument_names if agent is not None else set())
    }
    values = dict(agent.values) if agent is not None else {}
    missing = dict(agent.missing_headers) if agent is not None else {}
    for source, templates in applied:
        rendered, absent = render_override_templates(templates, headers)
        values.update(rendered)
        missing.update(absent)
        for argument in templates:
            owners.setdefault(argument, []).append(source)
    return ResolvedArgumentOverrides(
        values=values,
        missing_headers=missing,
        conflicts={
            **(agent.conflicts if agent is not None else {}),
            **{
                argument: sources
                for argument, sources in owners.items()
                if len(sources) > 1
            },
        },
        ambiguous_presets={
            **(agent.ambiguous_presets if agent is not None else {}),
            **ambiguous,
        },
    )
