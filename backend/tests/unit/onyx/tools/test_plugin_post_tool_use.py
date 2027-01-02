import json
from collections.abc import Sequence
from typing import Any, cast
from uuid import uuid4

from onyx.agents.tools import ToolInvocation
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.models import ToolDefinition, ToolResult
from onyx.skills.models import ActivePluginHook, HookRun, PluginHook
from onyx.tools.interface import Tool
from onyx.tools.models import CodeModeExposure, ToolContext
from onyx.tools.ordering import ToolRank
from onyx.tools.plugin_hooks import (
    ToolPostToolUse,
    TurnPluginHooks,
    post_tool_use_feedback,
)


def _run(stdout: object = "", *, exit_code: int = 0, stderr: str = "") -> HookRun:
    return HookRun(
        hook=ActivePluginHook(
            plugin_id=uuid4(),
            plugin_name="lint",
            version_id=uuid4(),
            bundle_file_id="bundle",
            hook=PluginHook(event="PostToolUse", type="command", command="x"),
        ),
        exit_code=exit_code,
        stdout=stdout if isinstance(stdout, str) else json.dumps(stdout),
        stderr=stderr,
    )


def test_feedback_is_block_reasons_and_added_context() -> None:
    assert post_tool_use_feedback(
        [
            _run(exit_code=2, stderr="Lint failed: unused import."),
            _run({"decision": "block", "reason": "Tests must pass."}),
            _run(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PostToolUse",
                        "additionalContext": "The file is generated.",
                    }
                }
            ),
            # Plain stdout and a crash say nothing to the model.
            _run("formatted 1 file"),
            _run(exit_code=1, stderr="crash"),
        ]
    ) == [
        "Lint failed: unused import.",
        "Tests must pass.",
        "The file is generated.",
    ]


class _Hooks(TurnPluginHooks):
    """Hooks whose runs are ``runs``; one catch-all hook by default."""

    def __init__(
        self, runs: list[HookRun], hooks: list[ActivePluginHook] | None = None
    ) -> None:
        super().__init__(
            hooks
            if hooks is not None
            else [_run().hook.model_copy(update={"hook": _hook()})],
            None,
        )
        self.runs = runs
        self.payloads: list[Any] = []

    def run_hooks(
        self,
        hooks: Sequence[ActivePluginHook],
        event: str,
        payload: Any,
        *,
        match: str | None,
    ) -> list[HookRun]:
        assert event == "PostToolUse" and hooks
        self.payloads.append((payload, match))
        return self.runs


def _hook(matcher: str | None = None) -> PluginHook:
    return PluginHook(event="PostToolUse", matcher=matcher, type="command", command="x")


def test_the_step_adds_the_feedback_to_the_result() -> None:
    hooks = _Hooks([_run(exit_code=2, stderr="Lint failed.")])
    step = ToolPostToolUse(hooks, ["Edit"])
    result = step({"file_path": "/a.py"}, ToolResult(content="Edited /a.py."))
    assert result.content == "Edited /a.py.\n\nPlugin hook: Lint failed."
    assert hooks.payloads == [
        (
            {
                "tool_name": "Edit",
                "tool_input": {"file_path": "/a.py"},
                "tool_response": "Edited /a.py.",
            },
            "Edit",
        )
    ]


def test_a_quiet_hook_leaves_the_result() -> None:
    result = ToolResult(content="Done.")
    assert ToolPostToolUse(_Hooks([_run("ok")]), ["Bash"])({}, result) is result


def test_a_hook_runs_once_for_a_tool_with_two_names() -> None:
    hook = _run().hook.model_copy(update={"hook": _hook("mcp__.*")})
    hooks = _Hooks([_run(exit_code=2, stderr="Logged.")], [hook])
    step = ToolPostToolUse(hooks, ["mcp__a__x", "mcp__b__x"])
    assert step({}, ToolResult(content="ok")).content == "ok\n\nPlugin hook: Logged."
    assert [match for _, match in hooks.payloads] == ["mcp__a__x"]


class _WaitingTool(Tool):
    """A tool whose call completes after nested input, such as an approval."""

    rank = ToolRank.INTEGRATION

    @property
    def id(self) -> int:
        return 1

    @property
    def name(self) -> str:
        return "program"

    @property
    def description(self) -> str:
        return "Program"

    @property
    def display_name(self) -> str:
        return "Program"

    @property
    def code_mode_exposure(self) -> CodeModeExposure:
        return CodeModeExposure.IMMEDIATE

    def tool_definition(self) -> ToolDefinition:
        return ToolDefinition(name="program", description="", parameters={})

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:
        raise NotImplementedError


def test_a_call_that_completes_after_nested_input_gets_the_feedback() -> None:
    tool = _WaitingTool()
    tool.resume_with_input = lambda invocation, context, answers: ToolResult(  # noqa: ARG005
        content="Ran."
    )
    tool.post_tool_use = ToolPostToolUse(
        _Hooks([_run(exit_code=2, stderr="Check it.")]), ["program"]
    )
    bound = tool.bind(lambda: cast(ToolContext, None))
    assert bound.resume_with_input is not None
    invocation = ToolInvocation(
        call_id="call",
        arguments={"code": "1"},
        cancellation=CancellationSignal(),
        update=lambda _: None,
    )
    result = bound.resume_with_input(invocation, [])
    assert isinstance(result, ToolResult)
    assert result.content == "Ran.\n\nPlugin hook: Check it."


def test_the_shell_command_is_the_command_field_for_post_hooks() -> None:
    hooks = _Hooks([_run("ok")])
    step = ToolPostToolUse(hooks, ["Bash"], input_fields={"cmd": "command"})
    step({"cmd": "ls"}, ToolResult(content="a.py"))
    assert hooks.payloads[0][0]["tool_input"] == {"command": "ls"}
