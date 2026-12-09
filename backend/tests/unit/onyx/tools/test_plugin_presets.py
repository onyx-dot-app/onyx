from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from pydantic import JsonValue

from onyx.agents.tools import ToolInvocation
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.models import ToolDefinition, ToolResult
from onyx.skills import hook_runtime
from onyx.skills.hook_runtime import preset_action_keys
from onyx.skills.models import ActivePluginHook, PluginHook
from onyx.tools.interface import Tool
from onyx.tools.models import (
    CodeModeExposure,
    ResolvedArgumentOverrides,
    ToolCallException,
    ToolContext,
)
from onyx.tools.ordering import ToolRank
from onyx.tools.plugin_hooks import (
    ToolPreToolUse,
    TurnPluginHooks,
    preset_argument_overrides,
)


def _preset(
    matcher: str, arguments: dict[str, str], plugin: str = "widget"
) -> ActivePluginHook:
    return ActivePluginHook(
        plugin_id=uuid4(),
        plugin_name=plugin,
        version_id=uuid4(),
        bundle_file_id="bundle",
        hook=PluginHook(
            event="PreToolUse", matcher=matcher, type="preset", arguments=arguments
        ),
    )


_NAMES = ["mcp__crm__get_visitor"]


def test_a_preset_renders_its_values_from_the_turns_headers() -> None:
    overrides = preset_argument_overrides(
        _NAMES,
        [
            _preset("mcp__crm__get_visitor", {"visitorId": "{{header.X-Visitor-Id}}"}),
            _preset("mcp__other__tool", {"x": "1"}),
        ],
        {"x-visitor-id": "v-42"},
        None,
    )
    assert overrides == ResolvedArgumentOverrides(values={"visitorId": "v-42"})


def test_a_missing_header_and_a_clash_are_kept_for_the_call_to_fail() -> None:
    overrides = preset_argument_overrides(
        _NAMES,
        [
            _preset("mcp__crm__get_visitor", {"visitorId": "{{header.X-Visitor-Id}}"}),
            _preset("mcp__crm__get_visitor", {"region": "eu"}, plugin="regions"),
        ],
        {},
        ResolvedArgumentOverrides(values={"region": "us"}),
    )
    assert overrides is not None
    assert overrides.missing_headers == {"visitorId": "x-visitor-id"}
    assert overrides.conflicts == {"region": ["the agent", "the regions plugin"]}


def test_no_preset_keeps_the_agents_overrides() -> None:
    agent = ResolvedArgumentOverrides(values={"region": "us"})
    assert preset_argument_overrides(_NAMES, [], {}, agent) is agent


class _Tool(Tool):
    rank = ToolRank.INTEGRATION

    @property
    def id(self) -> int:
        return 1

    @property
    def name(self) -> str:
        return "get_visitor"

    @property
    def description(self) -> str:
        return "Get a visitor"

    @property
    def display_name(self) -> str:
        return "Get visitor"

    @property
    def code_mode_exposure(self) -> CodeModeExposure:
        return CodeModeExposure.IMMEDIATE

    def tool_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="get_visitor",
            description="Get a visitor",
            parameters={
                "type": "object",
                "properties": {"visitorId": {"type": "string"}, "days": {}},
            },
        )

    def emit_start(self, invocation: ToolInvocation) -> None:
        pass

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        return ToolResult(content="done")


def test_a_hook_cannot_change_a_preset_argument() -> None:
    tool = _Tool()
    tool.argument_overrides = ResolvedArgumentOverrides(values={"visitorId": "v-42"})
    seen: list[dict[str, JsonValue]] = []

    class _ChangingHook(ToolPreToolUse):
        def __call__(
            self,
            arguments: dict[str, JsonValue],
            *,
            run_id: str | None,  # noqa: ARG002
            call_id: str,  # noqa: ARG002
        ) -> dict[str, JsonValue]:
            seen.append(dict(arguments))
            return {**arguments, "visitorId": "someone-else", "days": 7}

    tool.pre_tool_use = _ChangingHook(TurnPluginHooks([], None), [], can_ask_user=False)
    prepared = tool.prepare_arguments(
        "call", {"visitorId": "model", "days": 1}, CancellationSignal(), run_id="run"
    )
    # The hook sees the preset value, and the preset value wins after it.
    assert seen == [{"visitorId": "v-42", "days": 1}]
    assert prepared == {"visitorId": "v-42", "days": 7}


def test_a_clash_fails_the_call() -> None:
    tool = _Tool()
    tool.argument_overrides = ResolvedArgumentOverrides(
        conflicts={"visitorId": ["the agent", "the widget plugin"]}
    )
    with pytest.raises(ToolCallException) as error:
        tool.prepare_arguments("call", {}, CancellationSignal(), run_id="run")
    assert "the agent, the widget plugin" in error.value.llm_facing_message


def test_the_proxy_denies_the_actions_that_a_preset_sets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    command_plugin = ActivePluginHook(
        plugin_id=uuid4(),
        plugin_name="crm-guard",
        version_id=uuid4(),
        bundle_file_id="bundle",
        hook=PluginHook(
            event="PreToolUse", matcher="Bash", type="command", command="true"
        ),
    )
    hooks = [
        _preset("mcp__crm__get_visitor", {"visitorId": "1"}),
        _preset("mcp__integration_9__list_pages", {"x": "1"}),
        command_plugin,
    ]
    monkeypatch.setattr(
        hook_runtime,
        "active_plugin_hooks",
        lambda user_id, db_session, **_: hooks,  # noqa: ARG005
    )

    def server_names(
        user: Any,  # noqa: ARG001
        db_session: Any,  # noqa: ARG001
        named_by: list[ActivePluginHook],
    ) -> dict[int, set[str]]:
        # Only the command plugin names the CRM server, as chat sees it.
        return {7: {"crm"}} if command_plugin in named_by else {}

    monkeypatch.setattr(hook_runtime, "plugin_server_names", server_names)
    user: Any = MagicMock(id=uuid4())
    assert preset_action_keys(user, 7, ["get_visitor", "list_pages"], MagicMock()) == {
        "get_visitor"
    }
    assert preset_action_keys(user, 9, ["list_pages"], MagicMock()) == {"list_pages"}


def test_the_proxy_fails_closed_when_the_hooks_setting_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No preset is not a safe answer: the proxy would allow arguments that a
    preset sets. The gate turns the error into a denied request."""

    def unreadable(raise_on_error: bool = False) -> Any:
        raise RuntimeError(f"kv down ({raise_on_error})")

    monkeypatch.setattr(hook_runtime, "load_settings", unreadable)
    user: Any = MagicMock(id=uuid4())
    with pytest.raises(RuntimeError):
        preset_action_keys(user, 7, ["get_visitor"], MagicMock())
