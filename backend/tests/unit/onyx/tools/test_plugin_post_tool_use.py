import json
from typing import Any
from uuid import uuid4

from onyx.llm.models import ToolResult
from onyx.skills.hook_runtime import ActivePluginHook, HookRun
from onyx.skills.models import PluginHook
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
    def __init__(self, runs: list[HookRun]) -> None:
        super().__init__([], None)
        self.runs = runs
        self.payloads: list[Any] = []

    def run(self, event: str, payload: Any, *, match: str | None) -> list[HookRun]:
        assert event == "PostToolUse"
        self.payloads.append((payload, match))
        return self.runs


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
