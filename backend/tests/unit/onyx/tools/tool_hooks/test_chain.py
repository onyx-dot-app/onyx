"""The chain of steps that set a tool call's arguments: the hooks of plugins,
the agent's argument overrides, then the agent's hook."""

import pytest
from pydantic import JsonValue

from onyx.llm.cancellation import CancellationSignal
from onyx.llm.models import ToolDefinition
from onyx.tools.models import ResolvedArgumentOverrides, ToolCallException
from onyx.tools.tool_hooks.models import (
    AGENT_HOOK_SOURCE,
    ResolvedToolHook,
    ToolHookSource,
    ToolHookSourceKind,
)
from tests.unit.onyx.agents.fakes import EchoTool

# Each script adds its name to `trail`, so the output shows the order of the
# steps and that each one got the arguments of the step before it.
APPEND_TO_TRAIL = """
arguments = hook_input()["arguments"]
{{"arguments": {{**arguments, "trail": arguments.get("trail", "") + "{name}", "{sets}": "{name}"}}}}
"""


class _TrackTool(EchoTool):
    def tool_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self.name,
            description=self.description,
            parameters={
                "type": "object",
                "properties": {
                    name: {"type": "string"}
                    for name in ("event", "trail", "visitorId", "account", "region")
                },
            },
        )


def _plugin_hook(plugin: str, script: str, *sets: str) -> ResolvedToolHook:
    return ResolvedToolHook(
        source=ToolHookSource(kind=ToolHookSourceKind.PLUGIN, plugin_name=plugin),
        integration="Analytics",
        action="track",
        script=script,
        sets_arguments=frozenset(sets),
    )


def _agent_hook(script: str, *sets: str) -> ResolvedToolHook:
    return ResolvedToolHook(
        source=AGENT_HOOK_SOURCE,
        integration="Analytics",
        action="track",
        script=script,
        sets_arguments=frozenset(sets),
    )


def _prepare(tool: _TrackTool, arguments: dict[str, JsonValue]) -> dict[str, JsonValue]:
    return tool.prepare_arguments(arguments, CancellationSignal())


def test_the_steps_run_in_order_and_each_gets_the_output_before_it() -> None:
    tool = _TrackTool()
    # The agent's hook is first in the tuple: its place in the chain comes
    # from its source.
    tool.argument_hooks = (
        _agent_hook(APPEND_TO_TRAIL.format(name="c", sets="region"), "region"),
        _plugin_hook(
            "a", APPEND_TO_TRAIL.format(name="a", sets="visitorId"), "visitorId"
        ),
        _plugin_hook("b", APPEND_TO_TRAIL.format(name="b", sets="account"), "account"),
    )
    # The override runs between the plugin hooks and the agent's hook.
    tool.argument_overrides = ResolvedArgumentOverrides(values={"trail": "reset-"})

    arguments = _prepare(tool, {"event": "opened", "visitorId": "from-model"})

    assert arguments == {
        "event": "opened",
        "visitorId": "a",
        "account": "b",
        "region": "c",
        "trail": "reset-c",
    }


def test_a_deny_stops_the_chain() -> None:
    tool = _TrackTool()
    tool.argument_hooks = (
        _plugin_hook("a", '{"deny": "Not for this visitor."}'),
        # A later step that runs would fail the call with another message.
        _agent_hook('raise ValueError("the agent hook ran")'),
    )

    with pytest.raises(ToolCallException) as raised:
        _prepare(tool, {"event": "opened"})

    assert raised.value.llm_facing_message == "Not for this visitor."


@pytest.mark.parametrize(
    "hooks, overrides, first, second",
    [
        (
            (
                _plugin_hook("a", "{}", "visitorId"),
                _plugin_hook("b", "{}", "visitorId"),
            ),
            None,
            "the hook of the plugin 'a'",
            "the hook of the plugin 'b'",
        ),
        (
            (_plugin_hook("a", "{}", "visitorId"), _agent_hook("{}", "visitorId")),
            None,
            "the hook of the plugin 'a'",
            "the agent's hook",
        ),
        (
            (_agent_hook("{}", "visitorId"),),
            ResolvedArgumentOverrides(values={"visitorId": "fixed"}),
            "the agent's argument overrides",
            "the agent's hook",
        ),
    ],
)
def test_two_steps_that_set_one_argument_fail_the_call_with_both_names(
    hooks: tuple[ResolvedToolHook, ...],
    overrides: ResolvedArgumentOverrides | None,
    first: str,
    second: str,
) -> None:
    """No step runs: each script here would fail with another message."""
    tool = _TrackTool()
    tool.argument_hooks = hooks
    tool.argument_overrides = overrides

    with pytest.raises(ToolCallException) as raised:
        _prepare(tool, {"event": "opened"})

    message = raised.value.llm_facing_message
    assert f"{first} and {second} both set the 'visitorId' argument" in message


def test_the_model_s_schema_hides_the_arguments_of_every_step() -> None:
    tool = _TrackTool()
    tool.argument_hooks = (
        _plugin_hook("a", "{}", "visitorId"),
        _agent_hook("{}", "region"),
    )
    tool.argument_overrides = ResolvedArgumentOverrides(values={"account": "fixed"})

    properties = tool.model_tool_definition().parameters["properties"]

    assert isinstance(properties, dict)
    assert sorted(properties) == ["event", "trail"]
