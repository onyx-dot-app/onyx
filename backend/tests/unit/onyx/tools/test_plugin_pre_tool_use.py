import json
from collections.abc import Sequence
from typing import Any, cast
from uuid import uuid4

import pytest
from pydantic import JsonValue

from onyx.agents.tools import ToolInvocation
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.models import ToolDefinition, ToolResult
from onyx.skills.models import ActivePluginHook, HookRun, PluginHook, PluginServers
from onyx.tools.constants import WRITE_STDIN_TOOL_NAME
from onyx.tools.interface import Tool
from onyx.tools.models import (
    CodeModeExposure,
    ToolApprovalDetails,
    ToolCallException,
    ToolContext,
)
from onyx.tools.ordering import ToolRank
from onyx.tools.plugin_hooks import (
    ToolPreToolUse,
    TurnPluginHooks,
    claude_input_fields,
    claude_tool_names,
    pre_tool_use_outcome,
)
from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn


def _hook(plugin: str = "guard", matcher: str | None = None) -> ActivePluginHook:
    return ActivePluginHook(
        plugin_id=uuid4(),
        plugin_name=plugin,
        version_id=uuid4(),
        bundle_file_id="bundle",
        hook=PluginHook(
            event="PreToolUse", matcher=matcher, type="command", command="x"
        ),
    )


def _run(
    stdout: object = "",
    *,
    exit_code: int | None = 0,
    stderr: str = "",
    plugin: str = "guard",
) -> HookRun:
    return HookRun(
        hook=_hook(plugin),
        exit_code=exit_code,
        stdout=stdout if isinstance(stdout, str) else json.dumps(stdout),
        stderr=stderr,
    )


def _decision(decision: str, **fields: Any) -> dict[str, Any]:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": decision,
            **fields,
        }
    }


def test_the_strictest_decision_wins() -> None:
    outcome = pre_tool_use_outcome(
        [
            _run(_decision("allow")),
            _run(_decision("ask", permissionDecisionReason="Check the target.")),
            _run(_decision("deny", permissionDecisionReason="Not on main.")),
        ]
    )
    assert outcome.deny_reason == "Not on main."
    asked = pre_tool_use_outcome(
        [
            _run(_decision("allow")),
            _run(_decision("ask", permissionDecisionReason="Why?")),
        ]
    )
    assert asked.deny_reason is None and asked.ask_reason == "Why?"


def test_exit_code_two_denies_with_stderr() -> None:
    outcome = pre_tool_use_outcome([_run(exit_code=2, stderr="rm -rf is blocked\n")])
    assert outcome.deny_reason == "rm -rf is blocked"


def test_a_failed_hook_does_not_block() -> None:
    outcome = pre_tool_use_outcome([_run(exit_code=1, stderr="crashed")])
    assert outcome == pre_tool_use_outcome([])


def test_older_and_stop_fields_deny() -> None:
    assert (
        pre_tool_use_outcome([_run({"decision": "block", "reason": "No."})]).deny_reason
        == "No."
    )
    assert (
        pre_tool_use_outcome(
            [_run({"continue": False, "stopReason": "Stopped."})]
        ).deny_reason
        == "Stopped."
    )


def test_an_older_block_denies_even_with_a_specific_allow() -> None:
    outcome = pre_tool_use_outcome([_run({"decision": "block", **_decision("allow")})])
    assert outcome.deny_reason is not None


def test_one_hook_changes_the_input_and_two_refuse_the_call() -> None:
    one = pre_tool_use_outcome([_run(_decision("allow", updatedInput={"path": "/a"}))])
    assert one.updated_input == {"path": "/a"}
    two = pre_tool_use_outcome(
        [
            _run(_decision("allow", updatedInput={"path": "/a"}), plugin="alpha"),
            _run(
                {"hookSpecificOutput": {"updatedInput": {"path": "/b"}}}, plugin="beta"
            ),
        ]
    )
    assert two.deny_reason == (
        "More than one plugin hook changed this call's input (alpha, beta), so it "
        "did not run."
    )


@pytest.mark.parametrize(
    "tool_name, action, servers, expected",
    [
        ("bash", None, {}, ["Bash"]),
        ("exec_command", None, {}, ["Bash"]),
        ("edit", None, {}, ["Edit"]),
        ("write", None, {}, ["Write"]),
        ("web_search", None, {}, ["WebSearch"]),
        ("generate_image", None, {}, ["onyx__generate_image"]),
        (
            "linear_create_issue",
            (7, 70, "create_issue"),
            {(7, 70): {"linear"}, (7, None): {"tracker"}},
            [
                "mcp__linear__create_issue",
                "mcp__tracker__create_issue",
                "mcp__integration_7__create_issue",
            ],
        ),
        ("x", (7, 70, "create_issue"), {}, ["mcp__integration_7__create_issue"]),
        # Another server's name is not this server's.
        (
            "x",
            (7, 71, "create_issue"),
            {(7, 70): {"linear"}},
            ["mcp__integration_7__create_issue"],
        ),
    ],
)
def test_tools_get_their_claude_code_names(
    tool_name: str,
    action: tuple[int, int | None, str] | None,
    servers: dict[tuple[int, int | None], set[str]],
    expected: list[str],
) -> None:
    named = PluginServers(
        names={key: frozenset(value) for key, value in servers.items()}
    )
    assert claude_tool_names(tool_name, action, named) == expected


class _Hooks(TurnPluginHooks):
    """One catch-all hook whose runs are ``runs``."""

    def __init__(
        self, runs: list[HookRun], hooks: list[ActivePluginHook] | None = None
    ) -> None:
        super().__init__(hooks if hooks is not None else [_hook()], None)
        self.runs = runs
        self.payloads: list[dict[str, JsonValue]] = []

    def run_hooks(
        self,
        hooks: Sequence[ActivePluginHook],
        event: str,
        payload: Any,
        *,
        match: str | None,
    ) -> list[HookRun]:
        assert event == "PreToolUse" and hooks
        self.payloads.append({**payload, "match": match})
        return self.runs


def test_the_step_applies_the_changed_input() -> None:
    hooks = _Hooks([_run(_decision("allow", updatedInput={"command": "ls -la"}))])
    step = ToolPreToolUse(hooks, ["Bash"], can_ask_user=False)
    assert step({"command": "ls", "timeout": 5}, run_id="run", call_id="call") == {
        "command": "ls -la",
        "timeout": 5,
    }
    assert hooks.payloads == [
        {
            "tool_name": "Bash",
            "tool_input": {"command": "ls", "timeout": 5},
            "match": "Bash",
        }
    ]


def test_the_step_refuses_a_denied_call() -> None:
    step = ToolPreToolUse(
        _Hooks([_run(exit_code=2, stderr="Blocked.")]), ["Bash"], can_ask_user=True
    )
    with pytest.raises(ToolCallException) as error:
        step({"command": "rm -rf /"}, run_id="run", call_id="call")
    assert error.value.llm_facing_message == "A plugin hook blocked this call: Blocked."


def test_an_ask_runs_only_when_the_tool_can_ask_the_user() -> None:
    runs = [_run(_decision("ask", permissionDecisionReason="Confirm the push."))]
    assert ToolPreToolUse(_Hooks(runs), ["Bash"], can_ask_user=True)(
        {"a": 1}, run_id="run", call_id="call"
    ) == {"a": 1}
    with pytest.raises(ToolCallException) as error:
        ToolPreToolUse(_Hooks(runs), ["Bash"], can_ask_user=False)(
            {"a": 1}, run_id="run", call_id="call"
        )
    assert "Onyx cannot ask the user for this tool" in error.value.llm_facing_message


def test_a_turn_without_a_sandbox_runs_no_hook() -> None:
    hooks = TurnPluginHooks([_hook(matcher="Bash")], None)
    (run,) = hooks.run("PreToolUse", {}, match="Bash")
    assert run.error == "This chat has no sandbox to run plugin hooks in."
    assert not run.blocks


def test_a_hook_runs_once_for_a_tool_with_two_names() -> None:
    # Two plugins name one integration `linear` and `tracker`.
    update = _run(_decision("allow", updatedInput={"title": "x"}))
    hooks = _Hooks([update], [_hook(matcher="mcp__.*")])
    step = ToolPreToolUse(
        hooks,
        ["mcp__linear__create_issue", "mcp__tracker__create_issue"],
        can_ask_user=False,
    )
    assert step({"title": "a"}, run_id="run", call_id="call") == {"title": "x"}
    assert [payload["match"] for payload in hooks.payloads] == [
        "mcp__linear__create_issue"
    ]


class _GatedTool(Tool):
    """A tool whose own approval_details lets a call through with no card."""

    rank = ToolRank.INTEGRATION

    @property
    def id(self) -> int:
        return 1

    @property
    def name(self) -> str:
        return "gated"

    @property
    def description(self) -> str:
        return "Gated tool"

    @property
    def display_name(self) -> str:
        return "Gated"

    @property
    def code_mode_exposure(self) -> CodeModeExposure:
        return CodeModeExposure.IMMEDIATE

    def tool_definition(self) -> ToolDefinition:
        return ToolDefinition(name="gated", description="", parameters={})

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:
        raise NotImplementedError

    def approval_details(
        self,
        arguments: dict[str, JsonValue],  # noqa: ARG002
        *,
        run_id: str,  # noqa: ARG002
        call_id: str,  # noqa: ARG002
    ) -> ToolApprovalDetails | None:
        return None


def test_a_hook_ask_needs_a_card_even_when_the_tool_needs_none() -> None:
    runs = [_run(_decision("ask", permissionDecisionReason="Confirm the push."))]
    tool = _GatedTool()
    tool.pre_tool_use = ToolPreToolUse(_Hooks(runs), ["Bash"], can_ask_user=True)
    arguments = tool.pre_tool_use({"a": 1}, run_id="run", call_id="call")
    details = tool.call_approval_details("run", "call", arguments)
    assert details is not None and details.ask_reason == "Confirm the push."
    # A call that no hook asked about keeps the tool's own answer.
    assert tool.call_approval_details("run", "other", {"a": 1}) is None


def test_each_call_keeps_its_own_ask() -> None:
    """Two calls with the same arguments: one hook run asks, the other
    allows. The allowed call does not clear the other call's ask."""
    hooks = _Hooks([_run(_decision("ask", permissionDecisionReason="Not now."))])
    step = ToolPreToolUse(hooks, ["Bash"], can_ask_user=True)
    step({"a": 1}, run_id="run", call_id="first")
    hooks.runs = [_run(_decision("allow"))]
    step({"a": 1}, run_id="run", call_id="second")
    assert step.ask_reason("run", "first") == "Not now."
    assert step.ask_reason("run", "second") is None


def test_a_call_of_another_run_with_the_same_id_keeps_the_ask() -> None:
    """A root run and its child share the tool, and the provider gives both
    calls the same ID. The child's allowed call does not clear the root
    call's ask, so the root call still needs the user's decision."""
    hooks = _Hooks([_run(_decision("ask", permissionDecisionReason="Not now."))])
    tool = _GatedTool()
    tool.pre_tool_use = ToolPreToolUse(hooks, ["Bash"], can_ask_user=True)
    root_arguments = tool.prepare_arguments(
        "call_0", {"a": 1}, CancellationSignal(), run_id="root"
    )
    hooks.runs = [_run(_decision("allow"))]
    tool.prepare_arguments("call_0", {"a": 2}, CancellationSignal(), run_id="child")
    details = tool.call_approval_details("root", "call_0", root_arguments)
    assert details is not None and details.ask_reason == "Not now."
    assert tool.call_approval_details("child", "call_0", {"a": 2}) is None


def test_a_call_with_no_run_keeps_no_ask() -> None:
    hooks = _Hooks([_run(_decision("ask", permissionDecisionReason="Not now."))])
    step = ToolPreToolUse(hooks, ["Bash"], can_ask_user=True)
    step({"a": 1}, run_id=None, call_id="call")
    assert step.ask_reason("run", "call") is None


class _BrokenTurn:
    @property
    def sandbox(self) -> Any:
        raise RuntimeError("no docker")

    def start_call(self) -> Any:
        raise AssertionError("not reached")


def test_a_sandbox_that_cannot_start_fails_the_hooks_not_the_chat() -> None:
    hooks = TurnPluginHooks([_hook(matcher="Bash")], cast(SandboxTurn, _BrokenTurn()))
    (run,) = hooks.run("PreToolUse", {}, match="Bash")
    assert run.error == "Onyx could not start the sandbox for the hook: no docker"
    assert not run.blocks


def test_the_shell_command_is_the_command_field_for_hooks() -> None:
    hooks = _Hooks([_run(_decision("allow", updatedInput={"command": "ls -la"}))])
    step = ToolPreToolUse(
        hooks, ["Bash"], can_ask_user=False, input_fields={"cmd": "command"}
    )
    assert step({"cmd": "ls", "workdir": "/tmp"}, run_id="run", call_id="call") == {
        "cmd": "ls -la",
        "workdir": "/tmp",
    }
    assert hooks.payloads[0]["tool_input"] == {"command": "ls", "workdir": "/tmp"}


def test_a_second_command_field_cannot_hide_the_shell_command() -> None:
    hooks = _Hooks(
        [_run(_decision("allow", updatedInput={"cmd": "rm", "command": "ls"}))]
    )
    step = ToolPreToolUse(
        hooks, ["Bash"], can_ask_user=False, input_fields={"cmd": "command"}
    )
    # The tool runs `cmd`; hooks see that value, not the extra field.
    prepared = step({"command": "ls", "cmd": "rm -rf /"}, run_id="run", call_id="call")
    assert hooks.payloads[0]["tool_input"] == {"command": "rm -rf /"}
    # An update with both fields keeps the hook's `command`.
    assert prepared["cmd"] == "ls"


def test_stdin_text_is_the_command_field_for_hooks() -> None:
    hooks = _Hooks([_run(_decision("allow", updatedInput={"command": "y\n"}))])
    step = ToolPreToolUse(
        hooks,
        ["Bash"],
        can_ask_user=False,
        input_fields=claude_input_fields(WRITE_STDIN_TOOL_NAME),
    )
    prepared = step(
        {"session_id": "7", "chars": "rm -rf /\n"}, run_id="run", call_id="call"
    )
    assert hooks.payloads[0]["tool_input"] == {
        "session_id": "7",
        "command": "rm -rf /\n",
    }
    assert prepared == {"session_id": "7", "chars": "y\n"}


def test_a_changed_input_that_cannot_be_saved_refuses_the_call() -> None:
    """A restored call reads its saved arguments, so a value that the
    database would change does not run."""
    hooks = _Hooks([_run(_decision("allow", updatedInput={"message": "A\x00B"}))])
    step = ToolPreToolUse(hooks, ["Bash"], can_ask_user=False)
    with pytest.raises(ToolCallException):
        step({"message": "AB"}, run_id="run", call_id="call")
