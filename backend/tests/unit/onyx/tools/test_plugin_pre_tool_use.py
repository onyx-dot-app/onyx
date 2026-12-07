import json
from typing import Any
from uuid import uuid4

import pytest
from pydantic import JsonValue

from onyx.skills.hook_runtime import ActivePluginHook, HookRun
from onyx.skills.models import PluginHook
from onyx.tools.models import ToolCallException
from onyx.tools.plugin_hooks import (
    ToolPreToolUse,
    TurnPluginHooks,
    claude_tool_names,
    pre_tool_use_outcome,
)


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
            (7, "create_issue"),
            {7: {"linear", "tracker"}},
            ["mcp__linear__create_issue", "mcp__tracker__create_issue"],
        ),
        ("x", (7, "create_issue"), {}, ["mcp__integration_7__create_issue"]),
    ],
)
def test_tools_get_their_claude_code_names(
    tool_name: str,
    action: tuple[int, str] | None,
    servers: dict[int, set[str]],
    expected: list[str],
) -> None:
    assert claude_tool_names(tool_name, action, servers) == expected


class _Hooks(TurnPluginHooks):
    def __init__(self, runs: list[HookRun]) -> None:
        super().__init__([], None)
        self.runs = runs
        self.payloads: list[dict[str, JsonValue]] = []

    def run(self, event: str, payload: Any, *, match: str | None) -> list[HookRun]:
        assert event == "PreToolUse"
        self.payloads.append({**payload, "match": match})
        return self.runs


def test_the_step_applies_the_changed_input() -> None:
    hooks = _Hooks([_run(_decision("allow", updatedInput={"command": "ls -la"}))])
    step = ToolPreToolUse(hooks, ["Bash"], can_ask_user=False)
    assert step({"command": "ls", "timeout": 5}) == {"command": "ls -la", "timeout": 5}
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
        step({"command": "rm -rf /"})
    assert error.value.llm_facing_message == "A plugin hook blocked this call: Blocked."


def test_an_ask_runs_only_when_the_tool_can_ask_the_user() -> None:
    runs = [_run(_decision("ask", permissionDecisionReason="Confirm the push."))]
    assert ToolPreToolUse(_Hooks(runs), ["Bash"], can_ask_user=True)({"a": 1}) == {
        "a": 1
    }
    with pytest.raises(ToolCallException) as error:
        ToolPreToolUse(_Hooks(runs), ["Bash"], can_ask_user=False)({"a": 1})
    assert "Onyx cannot ask the user for this tool" in error.value.llm_facing_message


def test_a_turn_without_a_sandbox_runs_no_hook() -> None:
    hooks = TurnPluginHooks([_hook(matcher="Bash")], None)
    (run,) = hooks.run("PreToolUse", {}, match="Bash")
    assert run.error == "This chat has no sandbox to run plugin hooks in."
    assert not run.blocks
